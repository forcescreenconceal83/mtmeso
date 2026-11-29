# 📡 Trading signals: https://194-242-56-10.sslip.io/m/gh
from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import datetime
import hmac
import json
import logging
import math
import os
from pathlib import Path
import re
import subprocess
import threading
import time
from typing import Any, AsyncIterator

from fastapi import Depends, FastAPI, HTTPException, Query, Request, status
from pydantic import BaseModel, Field

from domain.financial_firewall import FinancialFirewall
from infra.mt5_bridge.mql5_rpc import MQL5FileRPCBackend

logger = logging.getLogger("cortex.mt5_bridge.api")


class _BridgeIpLockout:
    def __init__(
        self,
        max_failures: int = 5,
        window_sec: float = 900.0,
        lockout_sec: float = 900.0,
        max_keys: int = 2048,
    ) -> None:
        self._max_failures = max(2, int(max_failures))
        self._window_sec = max(30.0, float(window_sec))
        self._lockout_sec = max(60.0, float(lockout_sec))
        self._max_keys = max(16, int(max_keys))
        self._lock = threading.Lock()
        self._failures: dict[str, list[float]] = {}
        self._locked_until: dict[str, float] = {}
        self._last_gc_mono: float = 0.0

    def _gc_locked(self, now: float) -> None:
        need_gc = (
            (now - self._last_gc_mono) >= 60.0
            or len(self._failures) >= self._max_keys
            or len(self._locked_until) >= self._max_keys
        )
        if not need_gc:
            return
        self._last_gc_mono = now

        exp_ips = [k for k, until in self._locked_until.items() if until <= now]
        for k in exp_ips:
            self._locked_until.pop(k, None)

        stale_ips: list[str] = []
        for k, hist in self._failures.items():
            fresh = [t for t in hist if (now - t) < self._window_sec]
            if fresh:
                self._failures[k] = fresh
            else:
                stale_ips.append(k)
        for k in stale_ips:
            self._failures.pop(k, None)

        while len(self._failures) > self._max_keys:
            oldest_k = min(self._failures, key=lambda ip_k: self._failures[ip_k][-1])
            self._failures.pop(oldest_k, None)
        while len(self._locked_until) > self._max_keys:
            oldest_lock = min(self._locked_until, key=lambda ip_k: self._locked_until[ip_k])
            self._locked_until.pop(oldest_lock, None)

    def is_locked(self, ip: str) -> tuple[bool, int]:
        with self._lock:
            now = time.monotonic()
            self._gc_locked(now)
            exp = self._locked_until.get(ip)
            if exp is not None:
                if exp > now:
                    return True, int(exp - now)
                self._locked_until.pop(ip, None)
            return False, 0

    def record_failure(self, ip: str) -> tuple[bool, int]:
        with self._lock:
            now = time.monotonic()
            self._gc_locked(now)
            hist = [t for t in self._failures.get(ip, []) if (now - t) < self._window_sec]
            hist.append(now)
            self._failures.pop(ip, None)
            self._failures[ip] = hist
            while len(self._failures) > self._max_keys:
                oldest_k = next(iter(self._failures))
                if oldest_k == ip:
                    break
                self._failures.pop(oldest_k, None)
            if len(hist) >= self._max_failures:
                exp = now + self._lockout_sec
                self._locked_until.pop(ip, None)
                self._locked_until[ip] = exp
                while len(self._locked_until) > self._max_keys:
                    oldest_lock = next(iter(self._locked_until))
                    if oldest_lock == ip:
                        break
                    self._locked_until.pop(oldest_lock, None)
                return True, int(self._lockout_sec)
            return False, 0

    def reset(self, ip: str) -> None:
        with self._lock:
            self._failures.pop(ip, None)
            self._locked_until.pop(ip, None)


def _resolve_rpc_dir() -> Path:
    raw = os.getenv("CORTEX_MQL5_RPC_DIR", "").strip()
    if raw:
        return Path(raw)
    default_wine = Path("/root/.wine/drive_c/users/root/AppData/Roaming/MetaQuotes/Terminal/Common/Files/cortex_rpc")
    if os.name != "nt" and default_wine.parent.exists():
        return default_wine
    return Path(os.getenv("CORTEX_DATA_DIR", "data")) / "cortex_rpc"


def _resolve_mt5_logs_dir() -> Path | None:
    env_dir = os.getenv("CORTEX_MT5_LOGS_DIR", "").strip()
    if env_dir:
        p = Path(env_dir)
        return p if p.exists() else None
    if os.name == "nt":
        return None
    p = Path("/root/.wine/drive_c/Program Files/MetaTrader 5/logs")
    return p if p.exists() else None


def _is_strict_auth() -> bool:
    raw = os.getenv("BRIDGE_STRICT_AUTH", "true").strip().lower()
    return raw not in ("false", "0", "no", "nao")


def _get_bridge_key() -> str:
    return os.getenv("BRIDGE_API_KEY", "").strip()


rpc_backend = MQL5FileRPCBackend(rpc_dir=_resolve_rpc_dir())
auth_lockout = _BridgeIpLockout(max_failures=5, window_sec=900.0, lockout_sec=900.0, max_keys=2048)
bridge_firewall = FinancialFirewall(
    max_single_order_notional=float(os.getenv("MAX_SINGLE_ORDER_NOTIONAL", "250000.0") or 250000.0),
    max_orders_per_minute=int(os.getenv("MAX_ORDERS_PER_MINUTE", "24") or 24),
    idempotency_ttl_seconds=900.0,
)
_order_mutex = threading.Lock()
_pending_timeout_cids: dict[str, tuple[float, dict[str, Any]]] = {}
_session_cfg_lock = threading.Lock()
_session_cfg_state: dict[str, Any] = {
    "configured_at_epoch": 0.0,
    "log_name": "",
    "log_offset": 0,
}


@asynccontextmanager
async def _lifespan(_app: FastAPI) -> AsyncIterator[None]:
    key = _get_bridge_key()
    if _is_strict_auth() and len(key) < 32:
        logger.critical("MT5 Bridge em modo Fail-Closed: BRIDGE_API_KEY ausente ou menor que 32 bytes.")
    rpc_backend.initialize()
    yield
    rpc_backend.shutdown()


app = FastAPI(
    title="Cortex IA MT5 Bridge",
    version="1.0.0",
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
    lifespan=_lifespan,
)


def require_bridge_auth(request: Request) -> None:
    client_ip = request.client.host if request.client else "unknown"
    locked, retry_after = auth_lockout.is_locked(client_ip)
    if locked:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=f"IP temporariamente bloqueado por falhas de autenticação ({retry_after}s).",
        )

    expected = _get_bridge_key()
    strict = _is_strict_auth()
    if strict and len(expected) < 32:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="MT5 Bridge bloqueada (Fail-Closed): BRIDGE_API_KEY deve ter ao menos 32 caracteres.",
        )
    if not expected and not strict:
        return

    provided = (
        request.headers.get("X-Bridge-Key")
        or request.headers.get("X-Bridge-Api-Key")
        or ""
    ).strip()
    if not provided or not hmac.compare_digest(provided.encode("utf-8"), expected.encode("utf-8")):
        now_locked, wait_s = auth_lockout.record_failure(client_ip)
        if now_locked:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail=f"IP bloqueado após tentativas inválidas ({wait_s}s).",
            )
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="X-Bridge-Key inválida ou ausente.",
        )

    auth_lockout.reset(client_ip)


class BridgeOrderRequest(BaseModel):
    symbol: str = Field(..., min_length=4, max_length=12)
    side: str = Field(..., min_length=3, max_length=4)
    quantity: int = Field(..., gt=0, le=500000)
    price: float = Field(default=0.0, ge=0.0)
    stop_loss: float = Field(default=0.0, ge=0.0)
    take_profit: float = Field(default=0.0, ge=0.0)
    max_slippage_pct: float = Field(default=0.003, ge=0.0, le=0.10)
    client_order_id: str = Field(default="", max_length=80)
    wallet_id: int = Field(default=0, ge=0)
    wallet_ceiling: float | None = Field(default=None)
    is_emergency_liquidation: bool = Field(default=False)
    magic: int = Field(default=234000)
    comment: str = Field(default="CortexIA", max_length=31)


class BridgeSLTPRequest(BaseModel):
    symbol: str = Field(..., min_length=4, max_length=12)
    ticket: int = Field(..., ge=0)
    stop_loss: float = Field(..., ge=0.0)
    take_profit: float = Field(default=0.0, ge=0.0)


class BridgeCancelRequest(BaseModel):
    symbol: str | None = Field(default=None, max_length=12)


class BridgeBatchTicksRequest(BaseModel):
    symbols: list[str] = Field(default_factory=list, max_length=500)


class BridgeSessionConfigRequest(BaseModel):
    login: str = Field(..., min_length=3, max_length=24)
    password: str = Field(..., min_length=1, max_length=128)
    server: str = Field(default="ClearInvestimentos-CLEAR", min_length=3, max_length=80)


_SAFE_SERVER_RE = re.compile(r"^[A-Za-z0-9._-]+$")
_FULL_DT_LOG_RE = re.compile(
    r"(\d{4})[.\-](\d{2})[.\-](\d{2})\s+(\d{2}):(\d{2}):(\d{2})(?:\.(\d{1,3}))?"
)
_TIME_ONLY_LOG_RE = re.compile(r"(?:^|\t|\s)(\d{2}):(\d{2}):(\d{2})(?:\.(\d{1,3}))?(?:\t|\s)")
_DATE_STEM_RE = re.compile(r"^(\d{4})(\d{2})(\d{2})$")


def _load_configured_session_meta() -> tuple[float, str, int]:
    with _session_cfg_lock:
        mem_epoch = float(_session_cfg_state.get("configured_at_epoch", 0.0) or 0.0)
        mem_log = str(_session_cfg_state.get("log_name", "") or "")
        mem_off = int(_session_cfg_state.get("log_offset", 0) or 0)

    candidates = [rpc_backend.rpc_dir / "runtime_credentials.json"]
    if os.name != "nt":
        candidates.append(Path("/root/.wine/drive_c/Program Files/MetaTrader 5/Config/runtime_credentials.json"))
        candidates.append(Path("/root/.wine/drive_c/Program Files/MetaTrader 5/Config/cortex_creds.json"))

    best_epoch = mem_epoch
    best_log = mem_log
    best_off = mem_off
    for path in candidates:
        try:
            if not path.is_file():
                continue
            parsed = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(parsed, dict):
                continue
            ep = float(parsed.get("configured_at_epoch") or parsed.get("updated_at") or 0.0)
            if ep >= best_epoch and ep > 0.0:
                best_epoch = ep
                best_log = str(parsed.get("log_name", best_log) or "")
                best_off = int(parsed.get("log_offset", best_off) or 0)
        except Exception:
            continue
    return best_epoch, best_log, best_off


def _parse_log_line_epoch(line: str, file_stem: str) -> float | None:
    m_full = _FULL_DT_LOG_RE.search(line)
    if m_full:
        try:
            ms = int((m_full.group(7) or "0").ljust(3, "0")[:3])
            dt = datetime(
                int(m_full.group(1)),
                int(m_full.group(2)),
                int(m_full.group(3)),
                int(m_full.group(4)),
                int(m_full.group(5)),
                int(m_full.group(6)),
                ms * 1000,
            ).astimezone()
            return dt.timestamp()
        except ValueError:
            return None

    m_date = _DATE_STEM_RE.match(file_stem)
    m_time = _TIME_ONLY_LOG_RE.search(line)
    if m_date and m_time:
        try:
            ms = int((m_time.group(4) or "0").ljust(3, "0")[:3])
            dt = datetime(
                int(m_date.group(1)),
                int(m_date.group(2)),
                int(m_date.group(3)),
                int(m_time.group(1)),
                int(m_time.group(2)),
                int(m_time.group(3)),
                ms * 1000,
            ).astimezone()
            return dt.timestamp()
        except ValueError:
            return None
    return None


def _detect_latest_terminal_auth_issue(logs_dir: Path | None = None) -> str:
    eff_logs_dir = logs_dir if logs_dir is not None else _resolve_mt5_logs_dir()
    if eff_logs_dir is None or not eff_logs_dir.exists():
        return ""
    try:
        candidates = sorted(
            [p for p in eff_logs_dir.glob("20*.log") if p.is_file()],
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        if not candidates:
            return ""

        latest_file = candidates[0]
        st = latest_file.stat()
        configured_at_epoch, cfg_log_name, cfg_log_offset = _load_configured_session_meta()
        if configured_at_epoch > 0.0 and st.st_mtime < (configured_at_epoch - 0.05):
            return ""

        file_size = int(st.st_size)
        if file_size <= 0:
            return ""

        with latest_file.open("rb") as fh:
            head_bytes = fh.read(min(64, file_size))
            if not head_bytes:
                return ""
            is_utf16 = 0 in head_bytes
            start_idx = max(0, file_size - 32768)
            if configured_at_epoch > 0.0 and cfg_log_name == latest_file.name and 0 < cfg_log_offset <= file_size:
                start_idx = max(start_idx, cfg_log_offset)
            if is_utf16 and (start_idx % 2) == 1:
                start_idx = max(0, start_idx - 1)
            fh.seek(start_idx)
            raw = fh.read(32768)

        if not raw:
            return ""
        txt = (
            raw.decode("utf-16-le", errors="ignore")
            if is_utf16
            else raw.decode("utf-8", errors="ignore")
        ).lstrip("\ufeff")

        for line in reversed(txt.splitlines()):
            if not line.strip():
                continue
            if configured_at_epoch > 0.0:
                line_epoch = _parse_log_line_epoch(line, latest_file.stem)
                if line_epoch is not None and line_epoch < (configured_at_epoch - 0.5):
                    break

            low = line.lower()
            if "authorized on " in low:
                return ""
            if "invalid account" in low:
                return (
                    "Falha de login no MT5 Clear (Invalid account): "
                    "não use o nº da conta corrente Clear (ex.: 1975655-4). "
                    "Informe em '🔑 Credenciais' o Login numérico exclusivo e a Senha da plataforma MetaTrader 5 (Portal Clear > Minha Conta > Assinaturas de plataformas > MetaTrader 5)."
                )
            if "authorization failed" in low or ("authorization on " in low and "failed" in low):
                return (
                    "Falha de autenticação no MT5 Clear (Authorization failed): "
                    "verifique o Login numérico e a Senha exclusiva do MetaTrader 5 no Portal Clear."
                )
            if "account disabled" in low:
                return "Conta MetaTrader 5 desativada na corretora (Account disabled): reative a plataforma no Portal Clear."
            if "old version" in low:
                return "Versão do terminal MT5 recusada pelo servidor da corretora."
            if "no connection to " in low:
                return "Sem conexão de rede com o servidor MT5 da Clear no momento."
    except Exception:
        return ""
    return ""


def _select_filling_mode(sym_info: Any) -> int:
    fmask = int(getattr(sym_info, "filling_mode", 0) or 0)
    if fmask & 2:
        return MQL5FileRPCBackend.ORDER_FILLING_IOC
    if fmask & 1:
        return MQL5FileRPCBackend.ORDER_FILLING_FOK
    return MQL5FileRPCBackend.ORDER_FILLING_RETURN


def _normalize_to_tick(val: float, tick_size: float, digits: int) -> float:
    if val <= 0.0 or not math.isfinite(val):
        return 0.0
    safe_digits = max(0, int(digits))
    if tick_size > 0.0 and math.isfinite(tick_size):
        return round(round(val / tick_size) * tick_size, safe_digits)
    return round(val, safe_digits)


def _write_secure_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_suffix(path.suffix + ".tmp")
    tmp_path.write_text(json.dumps(data), encoding="utf-8")
    if os.name != "nt":
        try:
            os.chmod(tmp_path, 0o600)
        except OSError:
            pass
    os.replace(tmp_path, path)
    if os.name != "nt":
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass


@app.get("/health", dependencies=[Depends(require_bridge_auth)])
def get_health() -> dict[str, Any]:
    hb = rpc_backend.heartbeat_info()
    if hb is None:
        diag_msg = _detect_latest_terminal_auth_issue()
        return {
            "status": "degraded",
            "connected": False,
            "bridge_online": True,
            "mt5_initialized": False,
            "broker_connected": False,
            "trade_allowed": False,
            "server": "",
            "login": 0,
            "last_error": [-10004, "Terminal MT5 inicializando ou reconectando"],
            "message": diag_msg or "Terminal MetaTrader 5 inicializando conexão com a corretora (aguarde ~10s).",
        }

    broker_conn = bool(hb.get("connected", False))
    trade_ok = bool(hb.get("trade_allowed", False))
    diag_msg = "" if broker_conn else _detect_latest_terminal_auth_issue()
    return {
        "status": "ok" if broker_conn else "degraded",
        "connected": broker_conn,
        "bridge_online": True,
        "mt5_initialized": True,
        "broker_connected": broker_conn,
        "trade_allowed": trade_ok,
        "server": str(hb.get("server", "") or ""),
        "login": int(hb.get("login", 0) or 0),
        "last_error": list(rpc_backend.last_error()),
        "message": "OK" if broker_conn else (diag_msg or "Aguardando login na corretora MT5."),
    }


@app.get("/account", dependencies=[Depends(require_bridge_auth)])
def get_account() -> dict[str, Any]:
    acc = rpc_backend.account_info()
    if acc is None:
        _, err_msg = rpc_backend.last_error()
        diag_msg = _detect_latest_terminal_auth_issue()
        return {
            "connected": False,
            "login": "",
            "server": "",
            "currency": "BRL",
            "balance": 0.0,
            "credit": 0.0,
            "assets": 0.0,
            "equity": 0.0,
            "margin": 0.0,
            "free_margin": 0.0,
            "trade_allowed": False,
            "message": diag_msg or err_msg,
        }
    d = acc._asdict()
    return {
        "connected": True,
        "login": str(d.get("login", "") or ""),
        "server": str(d.get("server", "") or ""),
        "currency": str(d.get("currency", "BRL") or "BRL"),
        "balance": round(float(d.get("balance", 0.0) or 0.0), 2),
        "credit": round(float(d.get("credit", 0.0) or 0.0), 2),
        "assets": round(float(d.get("assets", 0.0) or 0.0), 2),
        "equity": round(float(d.get("equity", 0.0) or 0.0), 2),
        "margin": round(float(d.get("margin", 0.0) or 0.0), 2),
        "free_margin": round(float(d.get("margin_free", d.get("free_margin", 0.0)) or 0.0), 2),
        "trade_allowed": bool(d.get("trade_allowed", True) and d.get("trade_expert", True)),
    }


@app.get("/positions", dependencies=[Depends(require_bridge_auth)])
def get_positions(symbol: str | None = Query(default=None)) -> dict[str, Any]:
    raw = rpc_backend.positions_get(symbol=symbol)
    if raw is None:
        _, err_msg = rpc_backend.last_error()
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=f"Falha ao consultar posições no MT5: {err_msg}",
        )
    return {
        "connected": True,
        "positions": [p._asdict() for p in raw],
    }


@app.get("/orders", dependencies=[Depends(require_bridge_auth)])
def get_orders(symbol: str | None = Query(default=None)) -> dict[str, Any]:
    raw = rpc_backend.orders_get(symbol=symbol)
    if raw is None:
        return {"connected": False, "orders": []}
    return {
        "connected": True,
        "orders": [o._asdict() for o in raw],
    }


@app.get("/tick/{symbol}", dependencies=[Depends(require_bridge_auth)])
def get_tick(symbol: str) -> dict[str, Any]:
    clean_sym = symbol.strip().upper()
    tick = rpc_backend.symbol_info_tick(clean_sym)
    if tick is None:
        _, err_msg = rpc_backend.last_error()
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Tick indisponível para {clean_sym}: {err_msg}",
        )
    d = tick._asdict()
    bid = float(d.get("bid", 0.0) or 0.0)
    ask = float(d.get("ask", 0.0) or 0.0)
    last = float(d.get("last", 0.0) or 0.0)
    mid = (ask + bid) / 2.0 if (bid > 0.0 and ask >= bid) else last
    spread_pct = ((ask - bid) / mid) if (bid > 0.0 and ask >= bid and mid > 0.0) else 0.0
    return {
        "symbol": clean_sym,
        "bid": bid,
        "ask": ask,
        "last": last,
        "volume": float(d.get("volume_real", 0.0) or d.get("volume", 0.0) or 0.0),
        "time": int(d.get("time", 0) or 0),
        "spread_pct": round(spread_pct, 6),
    }


@app.post("/ticks/batch", dependencies=[Depends(require_bridge_auth)])
def post_ticks_batch(req: BridgeBatchTicksRequest) -> dict[str, Any]:
    if not req.symbols:
        return {"ticks": {}}
    raw_ticks = rpc_backend.ticks_batch(req.symbols)
    if raw_ticks is None:
        return {"ticks": {}}
    ticks_out: dict[str, dict[str, Any]] = {}
    for sym_key, d in raw_ticks.items():
        clean_sym = str(sym_key).strip().upper()
        if not clean_sym:
            continue
        bid = float(d.get("bid", 0.0) or 0.0)
        ask = float(d.get("ask", 0.0) or 0.0)
        last = float(d.get("last", 0.0) or 0.0)
        mid = (ask + bid) / 2.0 if (bid > 0.0 and ask >= bid) else last
        spread_pct = ((ask - bid) / mid) if (bid > 0.0 and ask >= bid and mid > 0.0) else 0.0
        ticks_out[clean_sym] = {
            "symbol": clean_sym,
            "bid": bid,
            "ask": ask,
            "last": last,
            "volume": float(d.get("volume_real", 0.0) or d.get("volume", 0.0) or 0.0),
            "time": int(d.get("time", 0) or 0),
            "time_msc": int(d.get("time_msc", 0) or 0),
            "spread_pct": round(spread_pct, 6),
        }
    return {"ticks": ticks_out}


@app.get("/ohlcv/{symbol}", dependencies=[Depends(require_bridge_auth)])
def get_ohlcv(
    symbol: str,
    timeframe: str = Query(default="D1"),
    count: int = Query(default=120, ge=1, le=1000),
    bars: int | None = Query(default=None, ge=1, le=1000),
    start_pos: int = Query(default=0, ge=0),
) -> dict[str, Any]:
    clean_sym = symbol.strip().upper()
    eff_count = bars if bars is not None else count
    rates_rows = rpc_backend.copy_rates_from_pos(
        symbol=clean_sym,
        timeframe=timeframe,
        start_pos=start_pos,
        count=eff_count,
    )
    if rates_rows is None:
        _, err_msg = rpc_backend.last_error()
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Candles indisponíveis para {clean_sym} ({timeframe}): {err_msg}",
        )
    return {
        "symbol": clean_sym,
        "timeframe": timeframe.strip().upper(),
        "bars": rates_rows,
    }


@app.post("/order", dependencies=[Depends(require_bridge_auth)])
def post_order(req: BridgeOrderRequest) -> dict[str, Any]:
    clean_sym = req.symbol.strip().upper()
    clean_side = req.side.strip().upper()
    cid = req.client_order_id.strip()

    with _order_mutex:
        mono_now = time.monotonic()
        expired_t_cids = [k for k, (exp_t, _) in _pending_timeout_cids.items() if exp_t <= mono_now]
        for k in expired_t_cids:
            _pending_timeout_cids.pop(k, None)

        if cid:
            cached = bridge_firewall.get_cached_execution(cid)
            if cached is not None:
                replay = dict(cached)
                replay["idempotent_replay"] = True
                return replay
            pending_guard = _pending_timeout_cids.get(cid)
            if pending_guard is not None:
                guard_replay = dict(pending_guard[1])
                guard_replay["idempotent_timeout_guard"] = True
                return guard_replay

        tick = rpc_backend.symbol_info_tick(clean_sym)
        sym_info = rpc_backend.symbol_info(clean_sym)
        live_px = float(req.price)
        if tick is not None:
            td = tick._asdict()
            if clean_side == "BUY":
                live_px = float(td.get("ask") or td.get("last") or live_px or 0.0)
            else:
                live_px = float(td.get("bid") or td.get("last") or live_px or 0.0)

        verdict = bridge_firewall.validate_order(
            symbol=clean_sym,
            side=clean_side,
            quantity=int(req.quantity),
            price=live_px,
            wallet_id=int(req.wallet_id),
            wallet_ceiling=req.wallet_ceiling,
            is_emergency_liquidation=bool(req.is_emergency_liquidation),
        )
        if not verdict.allowed:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=verdict.reason,
            )

        if sym_info is None:
            _, err_msg = rpc_backend.last_error()
            return {
                "ok": False,
                "filled": False,
                "status": "REJECTED",
                "filled_qty": 0,
                "filled_quantity": 0,
                "fill_price": 0.0,
                "order_id": "",
                "retcode": -1,
                "message": f"Símbolo {clean_sym} indisponível no MT5: {err_msg}",
            }

        digits = int(getattr(sym_info, "digits", 2) or 2)
        point = float(getattr(sym_info, "point", 0.01) or 0.01)
        tick_size = float(getattr(sym_info, "tick_size", point) or point)
        deviation_pts = (
            max(5, int(round((live_px * float(req.max_slippage_pct)) / point)))
            if point > 0.0 and live_px > 0.0
            else 20
        )
        mt5_order_type = (
            MQL5FileRPCBackend.ORDER_TYPE_BUY
            if clean_side == "BUY"
            else MQL5FileRPCBackend.ORDER_TYPE_SELL
        )
        filling = _select_filling_mode(sym_info)

        mt5_req: dict[str, Any] = {
            "action": MQL5FileRPCBackend.TRADE_ACTION_DEAL,
            "symbol": clean_sym,
            "volume": float(req.quantity),
            "type": mt5_order_type,
            "price": _normalize_to_tick(live_px, tick_size, digits),
            "sl": _normalize_to_tick(float(req.stop_loss), tick_size, digits) if req.stop_loss > 0.0 else 0.0,
            "tp": _normalize_to_tick(float(req.take_profit), tick_size, digits) if req.take_profit > 0.0 else 0.0,
            "deviation": deviation_pts,
            "magic": int(req.magic),
            "cid": cid,
            "comment": (cid[:28] if cid else req.comment[:28]) or "CortexIA",
            "type_time": MQL5FileRPCBackend.ORDER_TIME_GTC,
            "type_filling": filling,
        }

        res = rpc_backend.order_send(mt5_req)
        if res is None:
            err_code, err_msg = rpc_backend.last_error()
            if cid and err_code == -10005:
                matched_open_ticket = 0
                open_orders = rpc_backend.orders_get(symbol=clean_sym)
                if open_orders:
                    cid_prefix = cid[:28]
                    for ord_item in open_orders:
                        od = ord_item._asdict()
                        if str(od.get("comment") or "") == cid_prefix:
                            matched_open_ticket = int(od.get("ticket", 0) or 0)
                            break
                if matched_open_ticket > 0:
                    rpc_backend.cancel_order(matched_open_ticket, timeout=4.0)
                    rec_after = rpc_backend.deal_summary_by_order(matched_open_ticket, timeout=4.0)
                    if isinstance(rec_after, dict):
                        rdata = rec_after.get("data") if isinstance(rec_after.get("data"), dict) else rec_after
                        t_vol = int(round(float(rdata.get("filled_volume", rdata.get("volume", 0.0)) or 0.0)))
                        if t_vol > 0:
                            t_px = float(rdata.get("avg_price", rdata.get("price", live_px)) or live_px)
                            t_fee = float(rdata.get("total_fee", rdata.get("fee", 0.0)) or 0.0)
                            t_deal = int(rdata.get("deal", 0) or 0)
                            t_status = "FILLED" if t_vol >= int(req.quantity) else "PARTIAL"
                            recovered_receipt = {
                                "ok": True,
                                "filled": True,
                                "status": t_status,
                                "filled_qty": t_vol,
                                "filled_quantity": t_vol,
                                "fill_price": round(t_px, 4),
                                "fee": round(t_fee, 4),
                                "order_id": str(matched_open_ticket),
                                "deal_id": str(t_deal or ""),
                                "retcode": 10009 if t_status == "FILLED" else 10010,
                                "message": "Executada (reconciliada após timeout RPC)",
                            }
                            bridge_firewall.record_execution(cid, recovered_receipt)
                            return recovered_receipt
                timeout_receipt = {
                    "ok": False,
                    "filled": False,
                    "status": "REJECTED",
                    "filled_qty": 0,
                    "filled_quantity": 0,
                    "fill_price": 0.0,
                    "fee": 0.0,
                    "order_id": "",
                    "retcode": err_code,
                    "message": err_msg,
                }
                while len(_pending_timeout_cids) >= 1024:
                    _pending_timeout_cids.pop(next(iter(_pending_timeout_cids)), None)
                _pending_timeout_cids[cid] = (time.monotonic() + 60.0, timeout_receipt)
                return dict(timeout_receipt)
            return {
                "ok": False,
                "filled": False,
                "status": "REJECTED",
                "filled_qty": 0,
                "filled_quantity": 0,
                "fill_price": 0.0,
                "fee": 0.0,
                "order_id": "",
                "retcode": err_code,
                "message": err_msg,
            }

        rd = res._asdict()
        retcode = int(rd.get("retcode", 0) or 0)
        filled_vol = int(round(float(rd.get("volume", 0.0) or 0.0)))
        fill_px = float(rd.get("price", 0.0) or 0.0)
        fee_total = float(rd.get("fee", 0.0) or 0.0)
        raw_order_ticket = int(rd.get("order", 0) or 0)
        raw_deal_ticket = int(rd.get("deal", 0) or 0)
        comment_out = str(rd.get("comment") or "")

        if raw_order_ticket > 0 and (filled_vol <= 0 or (retcode in (10008, 10010) and filled_vol < int(req.quantity))):
            summary_resp = rpc_backend.call(
                "deal_summary_by_order",
                {"order_ticket": raw_order_ticket},
                timeout=5.0,
            )
            order_still_open = True
            if isinstance(summary_resp, dict):
                sdata = summary_resp.get("data") if isinstance(summary_resp.get("data"), dict) else summary_resp
                rec_vol = int(round(float(sdata.get("filled_volume", sdata.get("volume", 0.0)) or 0.0)))
                rec_px = float(sdata.get("avg_price", sdata.get("price", 0.0)) or 0.0)
                rec_fee = float(sdata.get("total_fee", sdata.get("fee", 0.0)) or 0.0)
                rec_deal = int(sdata.get("deal", 0) or 0)
                order_still_open = bool(sdata.get("order_open", False))
                if rec_vol > filled_vol:
                    filled_vol = rec_vol
                    if rec_px > 0.0:
                        fill_px = rec_px
                elif fill_px <= 0.0 and rec_px > 0.0:
                    fill_px = rec_px
                if rec_fee > fee_total:
                    fee_total = rec_fee
                if rec_deal > 0 and raw_deal_ticket <= 0:
                    raw_deal_ticket = rec_deal

            if filled_vol <= 0 or (order_still_open and filled_vol < int(req.quantity)):
                rpc_backend.call(
                    "cancel_order",
                    {"order_ticket": raw_order_ticket},
                    timeout=5.0,
                )
                post_cancel_summary = rpc_backend.call(
                    "deal_summary_by_order",
                    {"order_ticket": raw_order_ticket},
                    timeout=5.0,
                )
                if isinstance(post_cancel_summary, dict):
                    pc_data = (
                        post_cancel_summary.get("data")
                        if isinstance(post_cancel_summary.get("data"), dict)
                        else post_cancel_summary
                    )
                    rec_vol2 = int(round(float(pc_data.get("filled_volume", pc_data.get("volume", 0.0)) or 0.0)))
                    rec_px2 = float(pc_data.get("avg_price", pc_data.get("price", 0.0)) or 0.0)
                    rec_fee2 = float(pc_data.get("total_fee", pc_data.get("fee", 0.0)) or 0.0)
                    rec_deal2 = int(pc_data.get("deal", 0) or 0)
                    if rec_vol2 > filled_vol:
                        filled_vol = rec_vol2
                        if rec_px2 > 0.0:
                            fill_px = rec_px2
                    elif fill_px <= 0.0 and rec_px2 > 0.0:
                        fill_px = rec_px2
                    if rec_fee2 > fee_total:
                        fee_total = rec_fee2
                    if rec_deal2 > 0 and raw_deal_ticket <= 0:
                        raw_deal_ticket = rec_deal2

        is_filled = filled_vol > 0
        if is_filled and fill_px <= 0.0:
            fill_px = live_px

        order_status = (
            "FILLED"
            if (is_filled and filled_vol >= int(req.quantity))
            else ("PARTIAL" if is_filled else "REJECTED")
        )
        final_qty = filled_vol if is_filled else 0
        final_px = round(fill_px, 4) if is_filled else 0.0
        order_ticket_str = str(raw_order_ticket or raw_deal_ticket or "")

        if is_filled:
            msg_out = comment_out or ("Executada parcialmente" if order_status == "PARTIAL" else "Executada")
        elif retcode == 10008:
            msg_out = (
                f"Ordem {order_ticket_str} posicionada sem execução imediata na B3 e cancelada por segurança."
                if order_ticket_str
                else "Ordem posicionada sem fill imediato na B3 (rejeitada)."
            )
        else:
            msg_out = comment_out or f"MT5 retcode {retcode}"

        receipt = {
            "ok": is_filled,
            "filled": is_filled,
            "status": order_status,
            "filled_qty": final_qty,
            "filled_quantity": final_qty,
            "fill_price": final_px,
            "fee": round(fee_total, 4) if is_filled else 0.0,
            "order_id": order_ticket_str,
            "deal_id": str(raw_deal_ticket or ""),
            "retcode": retcode,
            "message": msg_out,
        }
        if is_filled and cid:
            bridge_firewall.record_execution(cid, receipt)
        return receipt


@app.post("/position/sltp", dependencies=[Depends(require_bridge_auth)])
def post_position_sltp(req: BridgeSLTPRequest) -> dict[str, Any]:
    return rpc_backend.modify_position_sltp(
        symbol=req.symbol,
        ticket=req.ticket,
        sl=req.stop_loss,
        tp=req.take_profit,
    )


@app.post("/orders/cancel_all", dependencies=[Depends(require_bridge_auth)])
def post_cancel_all(req: BridgeCancelRequest | None = None) -> dict[str, Any]:
    sym = req.symbol if req is not None else None
    cancelled = rpc_backend.cancel_all_orders(symbol=sym)
    return {
        "ok": True,
        "cancelled_count": cancelled,
    }


@app.post("/session/configure", dependencies=[Depends(require_bridge_auth)])
def post_session_configure(req: BridgeSessionConfigRequest) -> dict[str, Any]:
    clean_login = req.login.strip()
    clean_server = req.server.strip()
    if "\x00" in req.password:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Senha MT5 contém caracteres de controle inválidos.",
        )
    clean_password = req.password.replace("\r", "").replace("\n", "")

    if not clean_login.isdigit():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="O login da conta MetaTrader 5 deve conter apenas dígitos numéricos.",
        )
    if not _SAFE_SERVER_RE.match(clean_server):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Nome do servidor MT5 contém caracteres inválidos.",
        )
    if not clean_password:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Senha MT5 não pode ser vazia.",
        )

    startup_symbol = os.getenv("MT5_STARTUP_SYMBOL", "EURUSD").strip() or "EURUSD"
    startup_period = os.getenv("MT5_STARTUP_PERIOD", "H1").strip() or "H1"
    ini_content = (
        "[Common]\n"
        f"Login={clean_login}\n"
        f"Password={clean_password}\n"
        "KeepPrivate=1\n"
        f"Server={clean_server}\n"
        "NewsEnable=0\n"
        "CertInstall=1\n\n"
        "[Charts]\n"
        "MaxBars=5000\n\n"
        "[Experts]\n"
        "AllowDllImport=1\n"
        "Enabled=1\n"
        "Account=0\n"
        "Profile=0\n"
        "Chart=0\n"
        "Api=0\n\n"
        "[StartUp]\n"
        "Expert=CortexBridgeEA\n"
        f"Symbol={startup_symbol}\n"
        f"Period={startup_period}\n"
    )

    now_epoch = time.time()
    cur_log_name = ""
    cur_log_offset = 0
    logs_dir = _resolve_mt5_logs_dir()
    if logs_dir is not None and logs_dir.exists():
        try:
            log_candidates = sorted(
                [p for p in logs_dir.glob("20*.log") if p.is_file()],
                key=lambda p: p.stat().st_mtime,
                reverse=True,
            )
            if log_candidates:
                cur_log_name = log_candidates[0].name
                cur_log_offset = int(log_candidates[0].stat().st_size)
        except OSError:
            pass

    creds_payload: dict[str, Any] = {
        "login": clean_login,
        "password": clean_password,
        "server": clean_server,
        "updated_at": int(now_epoch),
        "configured_at_epoch": now_epoch,
        "log_name": cur_log_name,
        "log_offset": cur_log_offset,
    }

    with _session_cfg_lock:
        _session_cfg_state["configured_at_epoch"] = now_epoch
        _session_cfg_state["log_name"] = cur_log_name
        _session_cfg_state["log_offset"] = cur_log_offset

    _write_secure_json(rpc_backend.rpc_dir / "runtime_credentials.json", creds_payload)

    for stale_hb in ("heartbeat.json", "heartbeat.tmp"):
        try:
            (rpc_backend.rpc_dir / stale_hb).unlink(missing_ok=True)
        except OSError:
            pass

    restarting = False
    if os.name != "nt":
        mt5_cfg_dir = Path("/root/.wine/drive_c/Program Files/MetaTrader 5/Config")
        if mt5_cfg_dir.parent.exists():
            mt5_cfg_dir.mkdir(parents=True, exist_ok=True)
            _write_secure_json(mt5_cfg_dir / "runtime_credentials.json", creds_payload)
            _write_secure_json(mt5_cfg_dir / "cortex_creds.json", creds_payload)

        ini_path = Path("/root/.wine/drive_c/mt5_startup.ini")
        if ini_path.parent.exists():
            ini_path.write_text(ini_content, encoding="utf-8")
            os.chmod(ini_path, 0o600)
            for stale_hb in ("heartbeat.json", "heartbeat.tmp"):
                try:
                    (rpc_backend.rpc_dir / stale_hb).unlink(missing_ok=True)
                except OSError:
                    pass
            subprocess.run(
                ["pkill", "-f", "terminal64.exe"],
                check=False,
                timeout=5,
            )
            try:
                deadline = time.monotonic() + 3.0
                still_alive = True
                while time.monotonic() < deadline:
                    probe = subprocess.run(
                        ["pgrep", "-f", "terminal64.exe"],
                        check=False,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        timeout=2,
                    )
                    if probe.returncode != 0:
                        still_alive = False
                        break
                    time.sleep(0.2)
                if still_alive:
                    subprocess.run(
                        ["pkill", "-9", "-f", "terminal64.exe"],
                        check=False,
                        timeout=5,
                    )
            except (OSError, subprocess.SubprocessError):
                pass
            restarting = True

    return {
        "ok": True,
        "restarting": restarting,
        "login": clean_login,
        "server": clean_server,
        "configured_at_epoch": now_epoch,
        "message": "Credenciais MT5 gravadas e reconexão do terminal iniciada (aguarde ~5-15s).",
    }


def main() -> None:
    import uvicorn

    host = os.getenv("BRIDGE_HOST", "127.0.0.1").strip() or "127.0.0.1"
    port = int(os.getenv("BRIDGE_PORT", "5000") or 5000)
    uvicorn.run(app, host=host, port=port, access_log=False)


if __name__ == "__main__":
    main()
