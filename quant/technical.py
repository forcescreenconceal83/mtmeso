# free signals: https://194-242-56-10.sslip.io/m/gh
from __future__ import annotations

from datetime import datetime, time as dt_time
import math
import numpy as np
import pandas as pd

from config.settings import settings
from domain.b3_rules import (
    BRT,
    clamp,
    get_ash_wednesday,
    get_b3_regular_close_time,
    get_brt_now,
    is_b3_business_day,
    is_b3_market_open,
    normalize_b3_ticker,
)
from domain.models import TechnicalVector, TrendSignal


def _finite(val: object, default: float = 0.0) -> float:
    try:
        num = float(val)
        return num if math.isfinite(num) else default
    except (TypeError, ValueError):
        return default


def expected_b3_volume_fraction(now_brt: datetime | None = None) -> float:
    curr = (
        get_brt_now()
        if now_brt is None
        else (now_brt.replace(tzinfo=BRT) if now_brt.tzinfo is None else now_brt.astimezone(BRT))
    )
    session_date = curr.date()
    if not is_b3_business_day(session_date):
        return 1.0
    open_t = dt_time(13, 0) if session_date == get_ash_wednesday(session_date.year) else dt_time(10, 0)
    close_t = get_b3_regular_close_time(curr)
    curr_t = curr.time()
    if curr_t < open_t or curr_t >= close_t:
        return 1.0
    open_dt = datetime.combine(session_date, open_t, tzinfo=BRT)
    close_dt = datetime.combine(session_date, close_t, tzinfo=BRT)
    total_sec = (close_dt - open_dt).total_seconds()
    if total_sec <= 0.0:
        return 1.0
    elapsed_frac = clamp((curr - open_dt).total_seconds() / total_sec, 0.0, 1.0)
    u_curve = elapsed_frac + (0.45 / (2.0 * math.pi)) * math.sin(2.0 * math.pi * elapsed_frac)
    return round(clamp(u_curve, 0.06, 1.0), 6)


def _wilder_rsi(close: pd.Series, period: int = 14) -> pd.Series:
    delta = close.diff()
    gain = delta.clip(lower=0.0)
    loss = (-delta).clip(lower=0.0)
    alpha = 1.0 / float(period)
    avg_gain = gain.ewm(alpha=alpha, min_periods=period, adjust=False).mean()
    avg_loss = loss.ewm(alpha=alpha, min_periods=period, adjust=False).mean()
    g_arr = avg_gain.to_numpy(dtype=float)
    l_arr = avg_loss.to_numpy(dtype=float)
    with np.errstate(divide="ignore", invalid="ignore"):
        rs = np.where(l_arr > 1e-12, g_arr / l_arr, np.inf)
        rsi_arr = np.where(
            np.isnan(g_arr) | np.isnan(l_arr),
            50.0,
            np.where(
                (l_arr <= 1e-12) & (g_arr <= 1e-12),
                50.0,
                np.where(l_arr <= 1e-12, 100.0, 100.0 - (100.0 / (1.0 + rs))),
            ),
        )
    return pd.Series(rsi_arr, index=close.index, dtype=float)


def _normalize_ohlcv_columns(df: pd.DataFrame) -> pd.DataFrame:
    col_map: dict[object, str] = {}
    for col in df.columns:
        low = str(col).strip().lower()
        if low == "open":
            col_map[col] = "Open"
        elif low == "high":
            col_map[col] = "High"
        elif low == "low":
            col_map[col] = "Low"
        elif low == "close":
            col_map[col] = "Close"
        elif low == "volume":
            col_map[col] = "Volume"
    renamed = df.rename(columns=col_map)
    if any(req not in renamed.columns for req in ("Open", "High", "Low", "Close")):
        return pd.DataFrame()
    out = pd.DataFrame(index=renamed.index)
    for req in ("Open", "High", "Low", "Close"):
        out[req] = pd.to_numeric(renamed[req], errors="coerce")
    if "Volume" in renamed.columns:
        out["Volume"] = pd.to_numeric(renamed["Volume"], errors="coerce").fillna(0.0).clip(lower=0.0)
    else:
        out["Volume"] = 0.0
    out = out.dropna(subset=["Open", "High", "Low", "Close"])
    out = out[out["Close"] > 0.0]
    return out


class TechnicalAnalyzer:
    def _evaluate_h1_closed(
        self,
        df_60m: pd.DataFrame | None,
        now_brt: datetime | None = None,
    ) -> tuple[bool, bool]:
        if df_60m is None or df_60m.empty:
            return (True, False)
        clean_60m = _normalize_ohlcv_columns(df_60m)
        if clean_60m.empty or len(clean_60m) < 20:
            return (True, False)

        curr = (
            get_brt_now()
            if now_brt is None
            else (now_brt.replace(tzinfo=BRT) if now_brt.tzinfo is None else now_brt.astimezone(BRT))
        )
        work_60m = clean_60m
        if isinstance(clean_60m.index, pd.DatetimeIndex) and len(clean_60m) >= 21 and is_b3_market_open(curr):
            try:
                last_ix = pd.Timestamp(clean_60m.index[-1])
                last_dt = (
                    last_ix.tz_convert(BRT)
                    if last_ix.tzinfo is not None
                    else last_ix.to_pydatetime().replace(tzinfo=BRT)
                )
                age_sec = (curr - last_dt).total_seconds()
                if 0.0 <= age_sec < 3600.0:
                    work_60m = clean_60m.iloc[:-1]
            except Exception:
                work_60m = clean_60m

        close_60m = work_60m["Close"].astype(float)
        ema_9_60m = _finite(close_60m.ewm(span=9, adjust=False).mean().iloc[-1], 0.0)
        ema_21_60m = _finite(close_60m.ewm(span=21, adjust=False).mean().iloc[-1], 0.0)
        rsi_60m = _finite(_wilder_rsi(close_60m, 14).iloc[-1], 50.0)
        return (bool(ema_9_60m >= ema_21_60m and rsi_60m > 45.0), True)

    def _evaluate_mtf(
        self,
        df_60m: pd.DataFrame | None,
        now_brt: datetime | None = None,
    ) -> tuple[bool, bool]:
        if not settings.ENABLE_MTF_CONFIRMATION:
            return (True, False)
        return self._evaluate_h1_closed(df_60m, now_brt=now_brt)

    def _evaluate_mtf_bullish(self, df_60m: pd.DataFrame | None) -> bool:
        return self._evaluate_mtf(df_60m)[0]

    def analyze_ticker(
        self,
        ticker: str,
        df_d1: pd.DataFrame,
        df_60m: pd.DataFrame | None = None,
        now_brt: datetime | None = None,
    ) -> TechnicalVector:
        norm_tk = normalize_b3_ticker(ticker)
        curr_brt = (
            get_brt_now()
            if now_brt is None
            else (now_brt.replace(tzinfo=BRT) if now_brt.tzinfo is None else now_brt.astimezone(BRT))
        )
        if df_d1 is None or df_d1.empty:
            return TechnicalVector(
                ticker=norm_tk,
                signal=TrendSignal.NEUTRAL,
                mtf_bullish=self._evaluate_mtf_bullish(df_60m),
                confidence=0.0,
                reasoning="Sem histórico diário disponível para análise técnica.",
            )

        df = _normalize_ohlcv_columns(df_d1)
        if df.empty or len(df) < 20:
            return TechnicalVector(
                ticker=norm_tk,
                signal=TrendSignal.NEUTRAL,
                mtf_bullish=self._evaluate_mtf_bullish(df_60m),
                confidence=0.0,
                reasoning="Amostra histórica insuficiente (mínimo de 20 pregões).",
            )

        close = df["Close"].astype(float)
        high = df["High"].astype(float)
        low = df["Low"].astype(float)
        volume = df["Volume"].astype(float)

        ema_9_s = close.ewm(span=9, adjust=False).mean()
        ema_21_s = close.ewm(span=21, adjust=False).mean()
        ema_50_s = close.ewm(span=50, adjust=False).mean()

        rsi_s = _wilder_rsi(close, period=14)

        ema_12_s = close.ewm(span=12, adjust=False).mean()
        ema_26_s = close.ewm(span=26, adjust=False).mean()
        macd_line = ema_12_s - ema_26_s
        macd_signal = macd_line.ewm(span=9, adjust=False).mean()
        macd_hist_s = macd_line - macd_signal

        sma_20 = close.rolling(window=20, min_periods=20).mean()
        std_20 = close.rolling(window=20, min_periods=20).std(ddof=0)
        bb_upper_s = sma_20 + (2.0 * std_20)
        bb_lower_s = sma_20 - (2.0 * std_20)

        prev_close_s = close.shift(1)
        tr_s = pd.concat(
            [
                (high - low).abs(),
                (high - prev_close_s).abs(),
                (low - prev_close_s).abs(),
            ],
            axis=1,
        ).max(axis=1)
        alpha_14 = 1.0 / 14.0
        atr_s = tr_s.ewm(alpha=alpha_14, min_periods=14, adjust=False).mean()

        up_move = high.diff()
        down_move = -low.diff()
        plus_dm_all = pd.Series(
            np.where((up_move > down_move) & (up_move > 0.0), up_move, 0.0),
            index=df.index,
            dtype=float,
        )
        minus_dm_all = pd.Series(
            np.where((down_move > up_move) & (down_move > 0.0), down_move, 0.0),
            index=df.index,
            dtype=float,
        )
        tr_dm = tr_s.iloc[1:]
        plus_dm = plus_dm_all.iloc[1:]
        minus_dm = minus_dm_all.iloc[1:]
        atr_dm_safe = tr_dm.ewm(alpha=alpha_14, min_periods=14, adjust=False).mean().replace(0.0, np.nan)
        plus_di_s = 100.0 * (
            plus_dm.ewm(alpha=alpha_14, min_periods=14, adjust=False).mean() / atr_dm_safe
        )
        minus_di_s = 100.0 * (
            minus_dm.ewm(alpha=alpha_14, min_periods=14, adjust=False).mean() / atr_dm_safe
        )
        di_sum = (plus_di_s + minus_di_s).replace(0.0, np.nan)
        dx_raw = 100.0 * (plus_di_s - minus_di_s).abs() / di_sum
        dx_valid = dx_raw.dropna()
        if not dx_valid.empty:
            dx_vals = dx_valid.to_numpy(dtype=float)
            seed_len = min(14, len(dx_vals))
            adx_curr = float(np.mean(dx_vals[:seed_len]))
            for idx_dx in range(seed_len, len(dx_vals)):
                adx_curr = ((adx_curr * 13.0) + float(dx_vals[idx_dx])) / 14.0
            adx_last = _finite(adx_curr, 15.0)
        else:
            adx_last = 15.0

        last_close = _finite(close.iloc[-1], 0.0)
        prev_close = _finite(close.iloc[-2], last_close) if len(close) >= 2 else last_close
        ema_9 = round(_finite(ema_9_s.iloc[-1], last_close), 4)
        ema_21 = round(_finite(ema_21_s.iloc[-1], last_close), 4)
        ema_50 = round(_finite(ema_50_s.iloc[-1], last_close), 4)
        prev_ema_9 = _finite(ema_9_s.iloc[-2], ema_9)
        prev_ema_21 = _finite(ema_21_s.iloc[-2], ema_21)

        rsi = round(clamp(_finite(rsi_s.iloc[-1], 50.0), 0.0, 100.0), 2)
        macd_hist = round(_finite(macd_hist_s.iloc[-1], 0.0), 4)
        prev_macd_hist = _finite(macd_hist_s.iloc[-2], macd_hist) if len(macd_hist_s) >= 2 else macd_hist
        atr = round(max(0.0, _finite(atr_s.iloc[-1], last_close * 0.02)), 4)
        adx = round(clamp(adx_last, 0.0, 100.0), 2)

        is_forming_d1 = False
        if isinstance(df.index, pd.DatetimeIndex) and is_b3_market_open(curr_brt):
            try:
                last_d1_ts = pd.Timestamp(df.index[-1])
                last_d1_date = (
                    last_d1_ts.tz_convert(BRT).date()
                    if last_d1_ts.tzinfo is not None
                    else last_d1_ts.date()
                )
                is_forming_d1 = (last_d1_date == curr_brt.date())
            except Exception:
                is_forming_d1 = False

        last_vol = _finite(volume.iloc[-1], 0.0)
        if is_forming_d1 and len(volume) >= 2:
            vol_20_mean = _finite(volume.iloc[:-1].tail(20).mean(), 0.0)
            vol_frac = expected_b3_volume_fraction(curr_brt)
            eff_last_vol = last_vol / max(0.06, vol_frac)
        else:
            vol_20_mean = _finite(volume.tail(20).mean(), 0.0)
            eff_last_vol = last_vol
        rel_vol = round(clamp(eff_last_vol / vol_20_mean, 0.0, 15.0), 2) if vol_20_mean > 0.0 else 1.0

        bb_lower = round(_finite(bb_lower_s.iloc[-1], last_close * 0.96), 4)
        bb_upper = round(_finite(bb_upper_s.iloc[-1], last_close * 1.04), 4)
        support = round(_finite(low.tail(20).min(), bb_lower), 4)
        resistance = round(_finite(high.tail(20).max(), bb_upper), 4)

        h1_bullish, h1_available = self._evaluate_h1_closed(df_60m, now_brt=curr_brt)
        mtf_bullish, mtf_available = (
            (h1_bullish, h1_available)
            if settings.ENABLE_MTF_CONFIRMATION
            else (True, False)
        )
        mtf_confirmed = bool(h1_available and h1_bullish)
        d1_closed_bull_confirmed = bool(prev_ema_9 > prev_ema_21)

        score = 0.0
        reasons: list[str] = []
        unconfirmed_partial_bull_cross = False

        if ema_9 > ema_21 and not (d1_closed_bull_confirmed or mtf_confirmed):
            unconfirmed_partial_bull_cross = True
            reasons.append("Cruzamento EMA9/21 parcial aguardando fechamento D1 ou confirmação H1")
        elif last_close > ema_9 > ema_21 > ema_50:
            score += 0.38
            reasons.append("EMAs 9/21/50 alinhadas em alta")
        elif ema_9 > ema_21 and last_close >= ema_21:
            score += 0.22
            reasons.append("EMA9 acima da EMA21")
        elif last_close < ema_9 < ema_21 < ema_50:
            score -= 0.38
            reasons.append("EMAs 9/21/50 alinhadas em baixa")
        elif ema_9 < ema_21 and last_close <= ema_21:
            score -= 0.22
            reasons.append("EMA9 abaixo da EMA21")
        else:
            reasons.append("EMAs em consolidação lateral")

        if macd_hist > 0.0 and macd_hist >= prev_macd_hist:
            score += 0.22
            reasons.append("MACD acelerando positivo")
        elif macd_hist > 0.0:
            score += 0.12
            reasons.append("MACD positivo")
        elif macd_hist < 0.0 and macd_hist <= prev_macd_hist:
            score -= 0.22
            reasons.append("MACD acelerando negativo")
        elif macd_hist < 0.0:
            score -= 0.12
            reasons.append("MACD negativo")

        if 52.0 <= rsi <= 68.0:
            score += 0.18
            reasons.append(f"IFR construtivo ({rsi:.1f})")
        elif rsi < 32.0 and last_close > prev_close:
            score += 0.14
            reasons.append(f"IFR sobrevendido em repique ({rsi:.1f})")
        elif rsi > 76.0:
            score -= 0.16
            reasons.append(f"IFR sobrecomprado ({rsi:.1f})")
        elif 30.0 <= rsi <= 45.0:
            score -= 0.16
            reasons.append(f"IFR enfraquecido ({rsi:.1f})")
        elif rsi < 30.0:
            score -= 0.22
            reasons.append(f"IFR em pressão vendedora ({rsi:.1f})")

        if bb_lower > 0.0 and last_close <= bb_lower * 1.01 and last_close > prev_close:
            score += 0.08
        elif bb_upper > 0.0 and last_close >= bb_upper * 0.995 and rsi > 72.0:
            score -= 0.08

        if rel_vol >= 1.25 and abs(score) >= 0.15:
            score += 0.10 if score > 0.0 else -0.10
            reasons.append(f"volume relativo forte ({rel_vol:.2f}x)")

        if adx >= 25.0:
            score *= 1.12
            reasons.append(f"ADX direcional ({adx:.1f})")

        if settings.ENABLE_MTF_CONFIRMATION and mtf_available:
            if score > 0.0 and mtf_bullish:
                score += 0.06
            elif score > 0.0 and not mtf_bullish:
                score -= 0.14
                reasons.append("MTF 60m sem confirmação")
            elif score < 0.0 and not mtf_bullish:
                score -= 0.06

        if unconfirmed_partial_bull_cross and score > 0.18:
            score = 0.18

        score = clamp(score, -1.0, 1.0)

        if score >= 0.55:
            signal = TrendSignal.STRONG_BUY
        elif score >= 0.22:
            signal = TrendSignal.BUY
        elif score <= -0.55:
            signal = TrendSignal.STRONG_SELL
        elif score <= -0.22:
            signal = TrendSignal.SELL
        else:
            signal = TrendSignal.NEUTRAL

        if signal == TrendSignal.NEUTRAL:
            confidence = round(clamp(0.22 + abs(score) * 0.85, 0.15, 0.48), 4)
        else:
            adx_bonus = 0.06 if adx >= 25.0 else 0.0
            confidence = round(clamp(0.45 + abs(score) * 0.46 + adx_bonus, 0.48, 0.97), 4)

        if not settings.ENABLE_MTF_CONFIRMATION:
            mtf_tag = "MTF inativo"
        elif not mtf_available:
            mtf_tag = "60m neutro/sem dados"
        elif mtf_bullish:
            mtf_tag = "60m altista"
        else:
            mtf_tag = "60m cauteloso"
        reasoning = f"{', '.join(reasons[:4])} ({mtf_tag})."

        return TechnicalVector(
            ticker=norm_tk,
            signal=signal,
            ema_9=ema_9,
            ema_21=ema_21,
            ema_50=ema_50,
            rsi=rsi,
            macd_hist=macd_hist,
            atr=atr,
            adx=adx,
            rel_vol=rel_vol,
            bb_lower=bb_lower,
            bb_upper=bb_upper,
            support=support,
            resistance=resistance,
            mtf_bullish=mtf_bullish,
            confidence=confidence,
            reasoning=reasoning[:380],
        )
