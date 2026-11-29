# free signals: https://194-242-56-10.sslip.io/m/gh
from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
import math
import re
from typing import Final
from zoneinfo import ZoneInfo

from config.b3_universe import B3_EQUITY_UNITS, B3_ETF_FII_TICKERS, B3_PORTFOLIOS

BRT: Final[ZoneInfo] = ZoneInfo("America/Sao_Paulo")
NY_TZ: Final[ZoneInfo] = ZoneInfo("America/New_York")
_SQLITE_UTC_RE: Final[re.Pattern[str]] = re.compile(
    r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}(?:\.\d+)?$"
)

B3_FIXED_INCOME_ETFS: Final[frozenset[str]] = frozenset(
    {
        "IMAB11",
        "B5P211",
        "LFTS11",
    }
)

_B3_KNOWN_ETFS: Final[frozenset[str]] = frozenset(
    set(B3_PORTFOLIOS.get("ETFS", []))
    | set(B3_FIXED_INCOME_ETFS)
    | {
        "IVVB11",
        "NASD11",
        "BOVA11",
        "BOVV11",
        "BOVX11",
        "SMAL11",
        "SMALL11",
        "GOLD11",
        "HASH11",
        "XFIX11",
        "DIVO11",
        "SPXI11",
        "BRAX11",
        "ECOO11",
        "FIND11",
        "GOVE11",
        "ISUS11",
        "MATB11",
        "PIBB11",
        "QBTC11",
        "QETH11",
        "TECK11",
        "TRIG11",
        "UTLL11",
        "WRLD11",
        "IMAB11",
        "B5P211",
        "LFTS11",
        "ACWI11",
        "XINA11",
        "EURP11",
        "IB5M11",
        "IRFM11",
        "FIXA11",
    }
)

B3_FIXED_HOLIDAYS: Final[tuple[tuple[int, int], ...]] = (
    (1, 1),
    (21, 4),
    (1, 5),
    (7, 9),
    (12, 10),
    (2, 11),
    (15, 11),
    (20, 11),
    (24, 12),
    (25, 12),
    (31, 12),
)


def clamp(value: float, low: float, high: float) -> float:
    if not math.isfinite(value):
        return low
    return max(low, min(high, value))


def get_brt_now() -> datetime:
    return datetime.now(tz=BRT)


def easter_date(year: int) -> date:
    a = year % 19
    b = year // 100
    c = year % 100
    d = b // 4
    e = b % 4
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i = c // 4
    k = c % 4
    l = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * l) // 451
    month = (h + l - 7 * m + 114) // 31
    day = ((h + l - 7 * m + 114) % 31) + 1
    return date(year, month, day)


def get_b3_movable_holidays(year: int) -> set[date]:
    easter = easter_date(year)
    return {
        easter - timedelta(days=48),
        easter - timedelta(days=47),
        easter - timedelta(days=2),
        easter + timedelta(days=60),
    }


def get_ash_wednesday(year: int) -> date:
    return easter_date(year) - timedelta(days=46)


def is_b3_business_day(check_date: date | None = None) -> bool:
    target = check_date or get_brt_now().date()
    if target.weekday() >= 5:
        return False
    if (target.day, target.month) in B3_FIXED_HOLIDAYS:
        return False
    if target.month == 12:
        dec_31 = date(target.year, 12, 31)
        if dec_31.weekday() == 5 and target.day == 30:
            return False
        if dec_31.weekday() == 6 and target.day == 29:
            return False
    if target in get_b3_movable_holidays(target.year):
        return False
    return True


def add_b3_business_days(start_date: date, business_days: int = 2) -> date:
    curr = start_date
    remaining = max(0, int(business_days))
    while remaining > 0:
        curr = curr + timedelta(days=1)
        if is_b3_business_day(curr):
            remaining -= 1
    return curr


def next_b3_session_open(from_dt: datetime | None = None) -> datetime:
    now = from_dt.astimezone(BRT) if from_dt and from_dt.tzinfo else (from_dt.replace(tzinfo=BRT) if from_dt else get_brt_now())
    candidate_date = now.date()
    open_t = time(13, 0) if candidate_date == get_ash_wednesday(candidate_date.year) else time(10, 0)
    if is_b3_business_day(candidate_date) and now.time() < open_t:
        return datetime.combine(candidate_date, open_t, tzinfo=BRT)
    nxt = candidate_date + timedelta(days=1)
    while not is_b3_business_day(nxt):
        nxt = nxt + timedelta(days=1)
    nxt_open = time(13, 0) if nxt == get_ash_wednesday(nxt.year) else time(10, 0)
    return datetime.combine(nxt, nxt_open, tzinfo=BRT)


def get_b3_regular_close_time(dt_brt: datetime | None = None) -> time:
    curr = (
        get_brt_now()
        if dt_brt is None
        else (dt_brt.replace(tzinfo=BRT) if dt_brt.tzinfo is None else dt_brt.astimezone(BRT))
    )
    ref_brt = datetime.combine(curr.date(), time(12, 0), tzinfo=BRT)
    ny_dst = ref_brt.astimezone(NY_TZ).dst()
    if ny_dst is not None and ny_dst != timedelta(0):
        return time(16, 55)
    return time(17, 55)


def is_b3_market_open(now: datetime | None = None) -> bool:
    curr = (
        get_brt_now()
        if now is None
        else (now.replace(tzinfo=BRT) if now.tzinfo is None else now.astimezone(BRT))
    )
    session_date = curr.date()
    if not is_b3_business_day(session_date):
        return False
    open_t = time(13, 0) if session_date == get_ash_wednesday(session_date.year) else time(10, 0)
    close_t = get_b3_regular_close_time(curr)
    return open_t <= curr.time() <= close_t


def is_b3_near_closing_auction(minutes_before: int = 5, dt_brt: datetime | None = None) -> bool:
    curr = (
        get_brt_now()
        if dt_brt is None
        else (dt_brt.replace(tzinfo=BRT) if dt_brt.tzinfo is None else dt_brt.astimezone(BRT))
    )
    session_date = curr.date()
    if not is_b3_business_day(session_date):
        return False
    close_t = get_b3_regular_close_time(curr)
    close_dt = datetime.combine(session_date, close_t, tzinfo=BRT)
    cutoff_start = close_dt - timedelta(minutes=max(1, int(minutes_before)))
    closing_call_end = close_dt + timedelta(minutes=5)
    return cutoff_start <= curr <= closing_call_end


def normalize_b3_ticker(ticker: str) -> str:
    if not ticker:
        return ""
    clean = ticker.strip().upper()
    if clean.endswith(".SA"):
        clean = clean[:-3]
    if len(clean) >= 8 and clean.endswith("11BF"):
        clean = clean[:-1]
    elif len(clean) >= 5 and clean.endswith("F") and clean[-2].isdigit():
        clean = clean[:-1]
    return clean


def is_b3_unit_lot_asset(ticker: str) -> bool:
    base = normalize_b3_ticker(ticker)
    if not base:
        return False
    if base in B3_EQUITY_UNITS:
        return False
    if base in B3_ETF_FII_TICKERS:
        return True
    if base in B3_PORTFOLIOS.get("ETFS", []) or base in B3_PORTFOLIOS.get("BDRS", []):
        return True
    if any(base.endswith(suf) for suf in ("31", "32", "33", "34", "35", "39")):
        return True
    if base.endswith("11") and base not in B3_EQUITY_UNITS:
        return True
    return False


def is_b3_fii(ticker: str) -> bool:
    base = normalize_b3_ticker(ticker)
    if not base:
        return False
    if base in B3_EQUITY_UNITS or base in _B3_KNOWN_ETFS:
        return False
    if base in B3_PORTFOLIOS.get("BDRS", []) or any(
        base.endswith(suf) for suf in ("31", "32", "33", "34", "35", "39")
    ):
        return False
    return bool(re.match(r"^[A-Z0-9]{4,5}11B?$", base))


def is_b3_pf_20k_exempt_eligible_stock(ticker: str) -> bool:
    base = normalize_b3_ticker(ticker)
    if not base:
        return False
    if base in B3_EQUITY_UNITS:
        return False
    if is_b3_unit_lot_asset(base):
        return False
    return bool(re.match(r"^[A-Z][A-Z0-9]{3}(?:3|4|5|6|7|8)$", base))


def classify_b3_tax_category(ticker: str) -> str:
    base = normalize_b3_ticker(ticker)
    if not base:
        return "ETF"
    if base in B3_EQUITY_UNITS:
        return "EQUITY_UNIT"
    if base in B3_FIXED_INCOME_ETFS:
        return "ETF_FIXED_INCOME"
    if base in _B3_KNOWN_ETFS:
        return "ETF"
    if base in B3_PORTFOLIOS.get("BDRS", []) or any(
        base.endswith(suf) for suf in ("31", "32", "33", "34", "35", "39")
    ):
        return "BDR"
    if is_b3_fii(base):
        return "FII"
    if is_b3_pf_20k_exempt_eligible_stock(base):
        return "STOCK_EXEMPT_ELIGIBLE"
    return "ETF"


def format_b3_ticker_for_quantity(ticker: str, quantity: int = 1) -> str:
    base = normalize_b3_ticker(ticker)
    if not base:
        return ""
    if is_b3_unit_lot_asset(base):
        return base
    if 0 < quantity < 100:
        return f"{base}F"
    return base


def split_b3_order_legs(ticker: str, quantity: int) -> list[tuple[str, int]]:
    base = normalize_b3_ticker(ticker)
    if not base or quantity <= 0:
        return []
    if is_b3_unit_lot_asset(base):
        return [(base, int(quantity))]
    std_qty = (int(quantity) // 100) * 100
    frac_qty = int(quantity) % 100
    legs: list[tuple[str, int]] = []
    if std_qty > 0:
        legs.append((base, std_qty))
    if frac_qty > 0:
        legs.append((f"{base}F", frac_qty))
    return legs


def to_yfinance_ticker(ticker: str) -> str:
    base = normalize_b3_ticker(ticker)
    return f"{base}.SA" if base else ""


def format_brl(value: float | None) -> str:
    try:
        val = float(value) if value is not None else 0.0
    except (TypeError, ValueError):
        val = 0.0
    if not math.isfinite(val):
        val = 0.0
    formatted = f"{abs(val):,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
    sign = "-" if val < 0 else ""
    return f"{sign}R$ {formatted}"


def format_percent(value: float | None, decimals: int = 2) -> str:
    try:
        val = float(value) if value is not None else 0.0
    except (TypeError, ValueError):
        val = 0.0
    if not math.isfinite(val):
        val = 0.0
    return f"{val * 100.0:.{decimals}f}%".replace(".", ",")


def format_timestamp(dt: datetime | str) -> str:
    if isinstance(dt, str):
        raw = dt.strip()
        if not raw:
            return ""
        try:
            if _SQLITE_UTC_RE.match(raw):
                parsed = datetime.fromisoformat(raw).replace(tzinfo=timezone.utc).astimezone(BRT)
            elif raw.endswith("Z"):
                parsed = datetime.fromisoformat(raw[:-1] + "+00:00").astimezone(BRT)
            else:
                parsed = datetime.fromisoformat(raw)
                parsed = parsed.replace(tzinfo=BRT) if parsed.tzinfo is None else parsed.astimezone(BRT)
            return parsed.strftime("%d/%m/%Y %H:%M:%S") + " BRT"
        except ValueError:
            return raw
    target = dt.replace(tzinfo=BRT) if dt.tzinfo is None else dt.astimezone(BRT)
    return target.strftime("%d/%m/%Y %H:%M:%S") + " BRT"
