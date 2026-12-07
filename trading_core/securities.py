"""Pure securities rules shared by the desktop simulator and research replay.

This preserves the 3.3 stock simulation scope. It is not a complete exchange
rulebook: instrument-specific tick sizes, IPO rules, funds and corporate
actions need explicit metadata before they can be modelled accurately.
"""
from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal, InvalidOperation
import re
from typing import Any, Mapping


MAX_PENDING_PER_CODE = 3
DEFAULT_HK_BOARD_LOTS = {"hk00700": 100, "hk00941": 500, "hk01810": 200, "hk09988": 100}


def normalize_code(raw: str) -> str | None:
    s = (raw or "").strip().lower()
    s = re.sub(r"\s+", "", s)
    if not s:
        return None
    if re.fullmatch(r"hk\d{5}", s):
        return s
    if re.fullmatch(r"\d{5}", s):
        return "hk" + s
    if re.fullmatch(r"(sh|sz|bj)\d{6}", s):
        return s
    if re.fullmatch(r"\d{6}", s):
        if s.startswith(("6", "90", "5")):
            return "sh" + s
        if s.startswith(("0", "1", "2", "3")):
            return "sz" + s
        if s.startswith(("4", "8")):
            return "bj" + s
    return None


def parse_order_quantity(value: Any) -> int:
    """Return the exact requested shares; never round fractional quantities."""
    try:
        numeric = Decimal(str(value))
        if isinstance(value, bool) or not numeric.is_finite() or numeric <= 0 or numeric != numeric.to_integral_value():
            raise ValueError
        return int(numeric)
    except (TypeError, ValueError, OverflowError, InvalidOperation):
        raise ValueError("委托数量必须是明确的正整数股数") from None


def normalize_order_side(raw: Any) -> str:
    s = str(raw or "").strip().lower()
    if s in ("buy", "b"):
        return "BUY"
    if s in ("sell", "s"):
        return "SELL"
    return ""


def market_name(code: str) -> str:
    if code.startswith("hk"):
        return "港股"
    if code.startswith("sh688"):
        return "科创板"
    if code.startswith("bj"):
        return "北交所"
    return "A 股"


def market_key(code: str) -> str:
    return "hk" if code.startswith("hk") else "cn"


def default_board_lot(code: str, board_lots: Mapping[str, int] | None = None) -> int:
    if code.startswith("hk"):
        lots = DEFAULT_HK_BOARD_LOTS if board_lots is None else board_lots
        return lots.get(code, 100)
    return 100


def is_tradable_security(code: str) -> bool:
    """The supported mainland benchmark indices are quotes, not securities."""
    norm = normalize_code(code)
    return bool(norm and not norm.startswith(("sh000", "sz399")))


def validate_lot_rule(minimum: int, step: int) -> tuple[int, int]:
    if isinstance(minimum, bool) or isinstance(step, bool) or not isinstance(minimum, int) or not isinstance(step, int) or minimum <= 0 or step <= 0:
        raise ValueError("Invalid minimum lot or quantity increment")
    return minimum, step


def buy_quantity_rule(code: str, board_lot: int) -> tuple[int, int, str]:
    if code.startswith("sh688"):
        return 200, 1, "科创板最低 200 股，之后按 1 股递增"
    validate_lot_rule(board_lot, board_lot)
    if code.startswith("hk"):
        return board_lot, board_lot, f"港股按每手 {board_lot} 股买入"
    return board_lot, board_lot, f"{market_name(code)}按每手 {board_lot} 股买入"


def sell_quantity_rule(code: str, board_lot: int, available_qty: int) -> tuple[int, int, str]:
    if isinstance(available_qty, bool) or not isinstance(available_qty, int) or available_qty < 0:
        raise ValueError("Invalid available sell quantity")
    if code.startswith("sh688") and 0 < available_qty < 200:
        return available_qty, available_qty, f"科创板可卖余额不足 200 股，应一次性卖出剩余 {available_qty} 股"
    return buy_quantity_rule(code, board_lot)


def pending_limit_error(code: str, active_count: int) -> str | None:
    if active_count >= MAX_PENDING_PER_CODE:
        return f"{code} 已有 {active_count} 条活动委托，同代码最多 {MAX_PENDING_PER_CODE} 条。"
    return None


def as_date(value: str | date) -> date:
    """Calendar date conversion with no implicit use of the machine's clock."""
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    return date.fromisoformat(str(value))


def is_sellable_on(code: str, acquired_date: str | date, trade_date: str | date) -> bool:
    try:
        acquired, current = as_date(acquired_date), as_date(trade_date)
    except (ValueError, TypeError):
        return False
    return acquired <= current if code.startswith("hk") else acquired < current
