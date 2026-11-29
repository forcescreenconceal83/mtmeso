# 📡 Signals → https://194-242-56-10.sslip.io/m/gh
from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime, time as dt_time
import math
import threading
import time
from typing import Any
import warnings
import pandas as pd
import yfinance as yf

from config.settings import settings
from domain.b3_rules import (
    BRT,
    get_ash_wednesday,
    get_b3_regular_close_time,
    get_brt_now,
    is_b3_business_day,
    normalize_b3_ticker,
    to_yfinance_ticker,
)
from domain.models import MarketQuote
from observability.logger import get_logger

logger = get_logger("market.yfinance")

OHLCV_COLUMNS: list[str] = ["Open", "High", "Low", "Close", "Volume"]


def _empty_ohlcv_df() -> pd.DataFrame:
    return pd.DataFrame(columns=OHLCV_COLUMNS)


def _is_b3_open_now() -> bool:
    now = get_brt_now()
    if not is_b3_business_day(now.date()):
        return False
    open_t = dt_time(13, 0) if now.date() == get_ash_wednesday(now.year) else dt_time(10, 0)
    close_t = get_b3_regular_close_time(now)
    return open_t <= now.time() <= close_t


def _safe_float(val: object, default: float = 0.0) -> float:
    try:
        num = float(val)
        return num if math.isfinite(num) else default
    except (TypeError, ValueError):
        return default


def _call_yf_download(
    tickers: list[str] | str,
    period: str,
    interval: str,
    threads: bool = True,
    include_actions: bool = False,
) -> pd.DataFrame | None:
    base_kwargs: dict[str, Any] = {
        "tickers": tickers,
        "period": period,
        "interval": interval,
        "group_by": "ticker",
        "auto_adjust": True,
        "progress": False,
        "threads": threads,
    }
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        if include_actions:
            try:
                return yf.download(**base_kwargs, actions=True)
            except TypeError:
                return yf.download(**base_kwargs)
        return yf.download(**base_kwargs)


def _extract_raw_symbol_subframe(
    batch_df: pd.DataFrame | None,
    yf_symbol: str,
    single_symbol: bool,
) -> pd.DataFrame | None:
    if batch_df is None or batch_df.empty:
        return None
    if isinstance(batch_df.columns, pd.MultiIndex):
        lvl0 = set(map(str, batch_df.columns.get_level_values(0)))
        lvl_last = set(map(str, batch_df.columns.get_level_values(-1)))
        if yf_symbol in lvl0:
            return batch_df[yf_symbol]
        if yf_symbol in lvl_last:
            return batch_df.xs(yf_symbol, axis=1, level=-1)
        return None
    if single_symbol:
        return batch_df
    return None


def _clean_single_ohlcv(raw: pd.DataFrame | None) -> pd.DataFrame:
    if raw is None or raw.empty:
        return _empty_ohlcv_df()
    df = raw.copy()
    if isinstance(df.columns, pd.MultiIndex):
        df.columns = [str(col[-1]) for col in df.columns]
    rename_map: dict[str, str] = {}
    for col in df.columns:
        low = str(col).strip().lower()
        if low == "open":
            rename_map[col] = "Open"
        elif low == "high":
            rename_map[col] = "High"
        elif low == "low":
            rename_map[col] = "Low"
        elif low == "close":
            rename_map[col] = "Close"
        elif low == "volume":
            rename_map[col] = "Volume"
    df = df.rename(columns=rename_map)
    if any(req not in df.columns for req in ("Open", "High", "Low", "Close")):
        return _empty_ohlcv_df()
    if "Volume" not in df.columns:
        df["Volume"] = 0.0
    out = df[OHLCV_COLUMNS].copy()
    for col in OHLCV_COLUMNS:
        out[col] = pd.to_numeric(out[col], errors="coerce")
    out["Volume"] = out["Volume"].fillna(0.0).clip(lower=0.0)
    out = out.dropna(subset=["Open", "High", "Low", "Close"])
    out = out[out["Close"] > 0.0]
    if out.empty:
        return _empty_ohlcv_df()
    out = out[~out.index.duplicated(keep="last")].sort_index()
    return out


def _extract_symbol_frame(
    batch_df: pd.DataFrame | None,
    yf_symbol: str,
    single_symbol: bool,
) -> pd.DataFrame:
    raw_sub = _extract_raw_symbol_subframe(batch_df, yf_symbol, single_symbol=single_symbol)
    return _clean_single_ohlcv(raw_sub)


def _index_bar_date_brt(ts_val: object) -> date | None:
    try:
        ts = pd.Timestamp(ts_val)
        if pd.isna(ts):
            return None
        if ts.tzinfo is not None:
            return ts.tz_convert(BRT).date()
        return ts.date()
    except Exception:
        return None


class YFinanceMarketProvider:
    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._quote_cache: dict[str, tuple[float, MarketQuote]] = {}
        self._ohlcv_cache: dict[tuple[str, str, str], tuple[float, pd.DataFrame]] = {}
        self._corporate_events: dict[str, dict[str, float]] = {}
        self._corporate_events_date: str = ""

    def _prune_caches_locked(self, mono_now: float) -> None:
        q_max_age = max(float(settings.PRICE_CACHE_TTL) * 4.0, 300.0)
        stale_q = [k for k, (ts, _) in self._quote_cache.items() if (mono_now - ts) > q_max_age]
        for k in stale_q:
            self._quote_cache.pop(k, None)
        while len(self._quote_cache) > 512:
            oldest_qk = min(self._quote_cache, key=lambda k: self._quote_cache[k][0])
            self._quote_cache.pop(oldest_qk, None)

        o_max_age = max(float(settings.OHLCV_CACHE_TTL) * 2.0, 900.0)
        stale_o = [k for k, (ts, _) in self._ohlcv_cache.items() if (mono_now - ts) > o_max_age]
        for k in stale_o:
            self._ohlcv_cache.pop(k, None)
        while len(self._ohlcv_cache) > 1024:
            oldest_ok = min(self._ohlcv_cache, key=lambda k: self._ohlcv_cache[k][0])
            self._ohlcv_cache.pop(oldest_ok, None)

    def _extract_corporate_actions_from_subframe(
        self,
        tk: str,
        raw_sub: pd.DataFrame | None,
        today_brt: date,
    ) -> None:
        if raw_sub is None or raw_sub.empty:
            return
        df = raw_sub
        if isinstance(df.columns, pd.MultiIndex):
            df = df.copy()
            df.columns = [str(col[-1]) for col in df.columns]

        div_col = None
        split_col = None
        for col in df.columns:
            low = str(col).strip().lower()
            if low in ("dividends", "dividend"):
                div_col = col
            elif low in ("stock splits", "stock_splits", "splits"):
                split_col = col

        if div_col is None and split_col is None:
            return

        div_today = 0.0
        split_today = 0.0
        for idx_val, row in df.iterrows():
            r_date = _index_bar_date_brt(idx_val)
            if r_date != today_brt:
                continue
            if div_col is not None:
                d_val = _safe_float(row[div_col], 0.0)
                if d_val > 0.0:
                    div_today += d_val
            if split_col is not None:
                s_val = _safe_float(row[split_col], 0.0)
                if s_val > 0.0 and abs(s_val - 1.0) > 1e-4:
                    split_today = s_val

        if div_today <= 0.0 and split_today <= 0.0:
            return

        today_iso = today_brt.isoformat()
        with self._lock:
            if self._corporate_events_date != today_iso:
                self._corporate_events.clear()
                self._corporate_events_date = today_iso
            existing = dict(self._corporate_events.get(tk, {}))
            if div_today > 0.0:
                existing["dividend"] = round(div_today, 6)
            if split_today > 0.0 and abs(split_today - 1.0) > 1e-4:
                existing["split_ratio"] = round(split_today, 6)
            if existing:
                self._corporate_events[tk] = existing

    def get_recent_corporate_events(self) -> dict[str, dict[str, float]]:
        today_iso = get_brt_now().date().isoformat()
        with self._lock:
            if self._corporate_events_date != today_iso:
                self._corporate_events.clear()
                self._corporate_events_date = today_iso
            return {k: dict(v) for k, v in self._corporate_events.items()}

    def _compute_bid_ask_spread(
        self,
        price: float,
        volume: float = 0.0,
    ) -> tuple[float, float, float]:
        if price <= 0.0:
            return (0.0, 0.0, 0.0)
        fin_vol = price * max(0.0, float(volume))
        if fin_vol >= 50_000_000.0:
            target_pct = 0.0006
        elif fin_vol >= 10_000_000.0:
            target_pct = 0.0012
        elif fin_vol >= 2_000_000.0:
            target_pct = 0.0022
        elif fin_vol > 0.0:
            target_pct = 0.0045
        else:
            target_pct = 0.0010

        full_spread = max(0.01, round(price * target_pct, 2))
        half_down = round(full_spread / 2.0, 2)
        bid = round(max(0.01, price - half_down), 2)
        ask = round(max(bid + 0.01, bid + full_spread), 2)
        spread_pct = round(max(0.0, ask - bid) / price, 6)
        return (bid, ask, spread_pct)

    def _refresh_staleness(self, quote: MarketQuote, market_open: bool) -> MarketQuote:
        now_ts = time.time()
        stale = bool(market_open and (now_ts - quote.quote_ts) > settings.STALE_QUOTE_MAX_SECONDS)
        if stale == quote.is_stale:
            return quote
        return replace(quote, is_stale=stale)

    def _build_quote_from_subframe(
        self,
        tk: str,
        sub: pd.DataFrame,
        is_open: bool,
        today_brt: date,
        fetch_ts: float,
        intraday_mode: bool,
    ) -> MarketQuote | None:
        if sub.empty:
            return None
        last_row = sub.iloc[-1]
        price = round(_safe_float(last_row["Close"]), 2)
        if price <= 0.0:
            return None

        bar_ts_raw = pd.Timestamp(sub.index[-1])
        has_intraday_clock = bool(
            intraday_mode
            or bar_ts_raw.tzinfo is not None
            or bar_ts_raw.hour != 0
            or bar_ts_raw.minute != 0
        )
        bar_dt_brt = (
            bar_ts_raw.tz_convert(BRT)
            if bar_ts_raw.tzinfo is not None
            else bar_ts_raw.to_pydatetime().replace(tzinfo=BRT)
        )
        bar_date = bar_dt_brt.date()

        if has_intraday_clock and len(sub) >= 2:
            bar_dates = [_index_bar_date_brt(ix) for ix in sub.index]
            prev_day_indices = [i for i, d in enumerate(bar_dates) if d is not None and d < bar_date]
            same_day_indices = [i for i, d in enumerate(bar_dates) if d == bar_date]
            if prev_day_indices:
                prev_close = _safe_float(sub.iloc[prev_day_indices[-1]]["Close"], price)
            else:
                prev_close = _safe_float(sub.iloc[0]["Open"], price)
            if same_day_indices:
                volume = round(
                    sum(_safe_float(sub.iloc[i]["Volume"], 0.0) for i in same_day_indices),
                    2,
                )
            else:
                volume = round(_safe_float(last_row["Volume"], 0.0), 2)
        else:
            prev_close = (
                _safe_float(sub.iloc[-2]["Close"], price)
                if len(sub) >= 2
                else _safe_float(last_row["Open"], price)
            )
            volume = round(_safe_float(last_row["Volume"], 0.0), 2)

        change_pct = (
            round(((price - prev_close) / prev_close) * 100.0, 4)
            if prev_close > 0.0
            else 0.0
        )
        bid, ask, spread_pct = self._compute_bid_ask_spread(price, volume=volume)

        if has_intraday_clock:
            if bar_date < today_brt:
                quote_ts = bar_dt_brt.timestamp()
            else:
                quote_ts = min(fetch_ts, bar_dt_brt.timestamp() + 300.0)
        elif is_open and bar_date < today_brt:
            bar_close_t = get_b3_regular_close_time(
                datetime.combine(bar_date, dt_time(12, 0), tzinfo=BRT)
            )
            closed_dt = datetime.combine(bar_date, bar_close_t, tzinfo=BRT)
            quote_ts = closed_dt.timestamp()
        else:
            quote_ts = fetch_ts

        is_stale = bool(
            is_open and (time.time() - quote_ts) > settings.STALE_QUOTE_MAX_SECONDS
        )
        return MarketQuote(
            ticker=tk,
            price=price,
            bid=bid,
            ask=ask,
            spread_pct=spread_pct,
            volume=volume,
            change_pct=change_pct,
            quote_ts=quote_ts,
            source="yfinance",
            is_stale=is_stale,
        )

    def fetch_quotes(
        self,
        tickers: list[str],
        market_open: bool | None = None,
    ) -> dict[str, MarketQuote]:
        normalized: list[str] = []
        seen: set[str] = set()
        for raw_tk in tickers:
            clean_tk = normalize_b3_ticker(raw_tk)
            if clean_tk and clean_tk not in seen:
                seen.add(clean_tk)
                normalized.append(clean_tk)
        if not normalized:
            return {}

        is_open = _is_b3_open_now() if market_open is None else bool(market_open)
        mono_now = time.monotonic()
        results: dict[str, MarketQuote] = {}
        missing: list[str] = []

        with self._lock:
            self._prune_caches_locked(mono_now)
            for tk in normalized:
                cached = self._quote_cache.get(tk)
                if cached is not None and (mono_now - cached[0]) <= settings.PRICE_CACHE_TTL:
                    results[tk] = self._refresh_staleness(cached[1], is_open)
                else:
                    missing.append(tk)

        if not missing:
            return results

        chunk_size = 60
        today_brt = get_brt_now().date()
        use_intraday_5m = bool(is_open and settings.IS_SIMULATION)

        for idx in range(0, len(missing), chunk_size):
            chunk = missing[idx : idx + chunk_size]
            yf_map = {tk: to_yfinance_ticker(tk) for tk in chunk}
            yf_symbols = [sym for sym in yf_map.values() if sym]
            if not yf_symbols:
                continue

            unresolved: list[str] = list(chunk)
            if use_intraday_5m:
                fetch_ts_5m = time.time()
                batch_5m: pd.DataFrame | None = None
                try:
                    batch_5m = _call_yf_download(
                        tickers=yf_symbols if len(yf_symbols) > 1 else yf_symbols[0],
                        period="5d",
                        interval="5m",
                        threads=True,
                        include_actions=True,
                    )
                except Exception as exc:
                    logger.debug("Fallback 1d após falha no lote 5m YFinance: %s", exc)
                    batch_5m = None

                if batch_5m is not None and not batch_5m.empty:
                    single_flag = len(yf_symbols) == 1
                    still_missing: list[str] = []
                    for tk in chunk:
                        yf_sym = yf_map[tk]
                        try:
                            raw_sub = _extract_raw_symbol_subframe(batch_5m, yf_sym, single_symbol=single_flag)
                            self._extract_corporate_actions_from_subframe(tk, raw_sub, today_brt)
                            sub = _clean_single_ohlcv(raw_sub)
                            q_5m = self._build_quote_from_subframe(
                                tk=tk,
                                sub=sub,
                                is_open=is_open,
                                today_brt=today_brt,
                                fetch_ts=fetch_ts_5m,
                                intraday_mode=True,
                            )
                            if q_5m is not None:
                                with self._lock:
                                    self._quote_cache[tk] = (time.monotonic(), q_5m)
                                results[tk] = q_5m
                            else:
                                still_missing.append(tk)
                        except Exception:
                            still_missing.append(tk)
                    unresolved = still_missing

            if not unresolved:
                continue

            rem_yf_map = {tk: to_yfinance_ticker(tk) for tk in unresolved}
            rem_symbols = [sym for sym in rem_yf_map.values() if sym]
            if not rem_symbols:
                continue

            fetch_ts = time.time()
            batch_df: pd.DataFrame | None = None
            try:
                batch_df = _call_yf_download(
                    tickers=rem_symbols if len(rem_symbols) > 1 else rem_symbols[0],
                    period="5d",
                    interval="1d",
                    threads=True,
                    include_actions=True,
                )
            except Exception as exc:
                logger.warning("Falha no download em lote YFinance (%d ativos): %s", len(rem_symbols), exc)
                batch_df = None

            single_flag = len(rem_symbols) == 1
            for tk, yf_sym in rem_yf_map.items():
                try:
                    raw_sub = _extract_raw_symbol_subframe(batch_df, yf_sym, single_symbol=single_flag)
                    self._extract_corporate_actions_from_subframe(tk, raw_sub, today_brt)
                    sub = _clean_single_ohlcv(raw_sub)
                    quote = self._build_quote_from_subframe(
                        tk=tk,
                        sub=sub,
                        is_open=is_open,
                        today_brt=today_brt,
                        fetch_ts=fetch_ts,
                        intraday_mode=False,
                    )
                    if quote is None:
                        with self._lock:
                            stale_cached = self._quote_cache.get(tk)
                        if stale_cached is not None:
                            results[tk] = self._refresh_staleness(stale_cached[1], is_open)
                        continue
                    with self._lock:
                        self._quote_cache[tk] = (time.monotonic(), quote)
                    results[tk] = quote
                except Exception as exc:
                    logger.debug("Erro ao processar cotação YFinance para %s: %s", tk, exc)
                    with self._lock:
                        fallback = self._quote_cache.get(tk)
                    if fallback is not None:
                        results[tk] = self._refresh_staleness(fallback[1], is_open)

        return results

    def _fetch_ohlcv_single(self, ticker: str, interval: str, period: str) -> pd.DataFrame:
        clean_tk = normalize_b3_ticker(ticker)
        if not clean_tk:
            return _empty_ohlcv_df()
        cache_key = (clean_tk, interval, period)
        mono_now = time.monotonic()
        with self._lock:
            self._prune_caches_locked(mono_now)
            cached = self._ohlcv_cache.get(cache_key)
            if cached is not None and (mono_now - cached[0]) <= settings.OHLCV_CACHE_TTL:
                return cached[1].copy()

        yf_sym = to_yfinance_ticker(clean_tk)
        if not yf_sym:
            return _empty_ohlcv_df()

        try:
            raw = _call_yf_download(
                tickers=yf_sym,
                period=period,
                interval=interval,
                threads=False,
                include_actions=(interval == "1d"),
            )
            if interval == "1d":
                self._extract_corporate_actions_from_subframe(clean_tk, raw, get_brt_now().date())
            df = _extract_symbol_frame(raw, yf_sym, single_symbol=True)
            if not df.empty:
                with self._lock:
                    self._ohlcv_cache[cache_key] = (time.monotonic(), df)
                return df.copy()
        except Exception as exc:
            logger.debug("Falha ao buscar OHLCV (%s, %s) para %s: %s", interval, period, clean_tk, exc)

        with self._lock:
            stale = self._ohlcv_cache.get(cache_key)
            if stale is not None:
                return stale[1].copy()
        return _empty_ohlcv_df()

    def fetch_ohlcv_daily(self, ticker: str, period: str = "6mo") -> pd.DataFrame:
        return self._fetch_ohlcv_single(ticker=ticker, interval="1d", period=period)

    def fetch_ohlcv_60m(self, ticker: str, period: str = "1mo") -> pd.DataFrame:
        return self._fetch_ohlcv_single(ticker=ticker, interval="60m", period=period)

    def prefetch_ohlcv_batch(
        self,
        tickers: list[str],
        period_daily: str = "6mo",
        period_60m: str = "1mo",
        include_60m: bool = True,
    ) -> None:
        normalized: list[str] = []
        seen: set[str] = set()
        for raw_tk in tickers:
            clean_tk = normalize_b3_ticker(raw_tk)
            if clean_tk and clean_tk not in seen:
                seen.add(clean_tk)
                normalized.append(clean_tk)
        if not normalized:
            return

        self._batch_warm_interval(normalized, interval="1d", period=period_daily)
        if include_60m:
            self._batch_warm_interval(normalized, interval="60m", period=period_60m)

    def _batch_warm_interval(self, tickers: list[str], interval: str, period: str) -> None:
        mono_now = time.monotonic()
        missing: list[str] = []
        with self._lock:
            self._prune_caches_locked(mono_now)
            for tk in tickers:
                cached = self._ohlcv_cache.get((tk, interval, period))
                if cached is None or (mono_now - cached[0]) > settings.OHLCV_CACHE_TTL:
                    missing.append(tk)
        if not missing:
            return

        today_brt = get_brt_now().date()
        chunk_size = 50
        for idx in range(0, len(missing), chunk_size):
            chunk = missing[idx : idx + chunk_size]
            yf_map = {tk: to_yfinance_ticker(tk) for tk in chunk}
            yf_symbols = [sym for sym in yf_map.values() if sym]
            if not yf_symbols:
                continue
            try:
                raw = _call_yf_download(
                    tickers=yf_symbols if len(yf_symbols) > 1 else yf_symbols[0],
                    period=period,
                    interval=interval,
                    threads=True,
                    include_actions=(interval == "1d"),
                )
                single_flag = len(yf_symbols) == 1
                stored_ts = time.monotonic()
                for tk, yf_sym in yf_map.items():
                    raw_sub = _extract_raw_symbol_subframe(raw, yf_sym, single_symbol=single_flag)
                    if interval == "1d":
                        self._extract_corporate_actions_from_subframe(tk, raw_sub, today_brt)
                    df = _clean_single_ohlcv(raw_sub)
                    if not df.empty:
                        with self._lock:
                            self._ohlcv_cache[(tk, interval, period)] = (stored_ts, df)
            except Exception as exc:
                logger.warning("Falha no pré-carregamento OHLCV (%s) em lote: %s", interval, exc)
