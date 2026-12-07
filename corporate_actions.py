"""Basic stock distributions for raw-price backtests.

Signal OHLC uses only distributions already effective at each observation;
fills always use the original raw OHLC. ``bonus_ratio`` and ``cash_per_share``
are the actual entitlement per old share. Optional ``reference_bonus_ratio``
and ``reference_cash_per_share`` are the exchange's ex-right reference terms,
which may differ when treasury shares do not participate.

This model supports integral bonus allocations and payment/share listing on
the ex-date. It raises for delayed entitlements rather than inventing cash or
sellable shares. Cash dividends are before personal holding-period income tax.
"""
from __future__ import annotations

from copy import deepcopy
from datetime import date
import math


def _day(value, field):
    if not isinstance(value, str) or date.fromisoformat(value).isoformat() != value:
        raise ValueError(f"Corporate action {field} must use YYYY-MM-DD")
    return value


def _nonnegative(value, field):
    if isinstance(value, bool):
        raise ValueError(f"Corporate action {field} must be finite and nonnegative")
    try:
        number = float(value)
    except (ValueError, TypeError) as error:
        raise ValueError(f"Corporate action {field} must be finite and nonnegative") from error
    if not math.isfinite(number) or number < 0:
        raise ValueError(f"Corporate action {field} must be finite and nonnegative")
    return number


def prepare_prices(rows: list[dict], actions: list[dict]) -> tuple[list[dict], list[dict]]:
    """Return copied causal signal rows and validated, observable actions.

    No historical row is rewritten after a future distribution. For effective
    reference terms ``d`` and ``r``, the current continuous price is
    ``raw_price * scale + offset``; update offset by ``old_scale * d`` and
    scale by ``1 + r``. Inverting that affine map gives current raw order prices.
    Events outside the supplied history cannot alter it. The caller must supply
    raw, unadjusted OHLC; mixing pre-adjusted OHLC with these events doubles the
    correction. A record-date gap containing intervening trading observations
    is unsupported because it needs a separate entitlement register.
    """
    validated = []
    seen_dates = set()
    for source in actions:
        if not isinstance(source, dict):
            raise ValueError("Corporate actions must be dictionaries")
        action = deepcopy(source)
        ex_date = _day(action.get("ex_date"), "ex_date")
        # Like bars after the requested end, an event outside the observable
        # history must not affect even validation of this replay. We have no
        # opening holdings before the supplied history starts.
        if not any(row["date"][:10] < ex_date for row in rows) or not any(
                row["date"][:10] >= ex_date for row in rows):
            continue
        record_date = _day(action.get("record_date"), "record_date")
        if record_date >= ex_date:
            raise ValueError("Corporate action record_date must precede ex_date")
        if ex_date in seen_dates:
            raise ValueError("Combine corporate actions with the same ex_date explicitly")
        seen_dates.add(ex_date)
        for field in ("bonus_ratio", "cash_per_share"):
            action[field] = _nonnegative(action.get(field), field)
        for field, actual in (("reference_bonus_ratio", "bonus_ratio"),
                              ("reference_cash_per_share", "cash_per_share")):
            action[field] = _nonnegative(action.get(field, action[actual]), field)
        if not (action["bonus_ratio"] or action["cash_per_share"]):
            raise ValueError("Corporate action must distribute shares or cash")
        pay_date = action.get("pay_date", ex_date)
        listed_date = action.get("shares_listed_date", ex_date)
        if action["cash_per_share"] and _day(pay_date, "pay_date") != ex_date:
            raise ValueError("Delayed dividend payment requires a separate entitlement ledger")
        if action["bonus_ratio"] and _day(listed_date, "shares_listed_date") != ex_date:
            raise ValueError("Delayed bonus share listing requires a separate entitlement ledger")
        action.update(pay_date=pay_date, shares_listed_date=listed_date)
        validated.append(action)

    prepared = []
    for action in sorted(validated, key=lambda item: item["ex_date"]):
        previous = [row for row in rows if row["date"][:10] < action["ex_date"]]
        following = [row for row in rows if row["date"][:10] >= action["ex_date"]]
        if not previous or not following:
            continue
        if any(action["record_date"] < row["date"][:10] < action["ex_date"] for row in previous):
            raise ValueError("Trading between record_date and ex_date requires an entitlement register")
        close = previous[-1]["close"]
        factor = (close - action["reference_cash_per_share"]) / close / (1 + action["reference_bonus_ratio"])
        if not 0 < factor <= 1:
            raise ValueError("Corporate action reference terms imply a nonpositive ex-right price")
        action.update(previous_observation=previous[-1]["date"], previous_close=close,
                      first_observation=following[0]["date"], price_factor=factor)
        prepared.append(action)

    position, scale, offset = 0, 1.0, 0.0
    signal_rows = []
    for raw in rows:
        while position < len(prepared) and prepared[position]["ex_date"] <= raw["date"][:10]:
            action = prepared[position]
            offset += scale * action["reference_cash_per_share"]
            scale *= 1 + action["reference_bonus_ratio"]
            position += 1
        signal_row = dict(raw)
        signal_row.update({field: raw[field] * scale + offset for field in ("open", "high", "low", "close")})
        signal_row.update(signal_price_scale=scale, signal_price_offset=offset)
        signal_rows.append(signal_row)
    return signal_rows, prepared


def raw_signal_response(response: dict, current_signal_row: dict, current_raw_row: dict) -> dict:
    """Copy returned signals into the current raw price basis.

    Reference prices remain subject to the ledger's confirmation-close check;
    this function does not replace an incorrect strategy reference with a valid
    one. Numeric identifiers, dates, MACD values and other evidence stay intact.
    """
    converted = dict(response)
    scale, offset = current_signal_row["signal_price_scale"], current_signal_row["signal_price_offset"]

    def rebase(obj):
        if isinstance(obj, dict):
            for key, value in obj.items():
                if isinstance(value, (int, float)) and not isinstance(value, bool) and (
                        key.endswith("_price") or key in ("low", "high", "range_low", "range_high")):
                    if key not in ("stop_price", "protection_price") or value > 0:
                        obj[key] = (value - offset) / scale
                elif isinstance(value, (dict, list)):
                    rebase(value)
        elif isinstance(obj, list):
            for item in obj:
                rebase(item)

    converted["signals"] = deepcopy(response.get("signals", []))
    for signal in converted["signals"]:
        exact_confirmation_close = signal.get("reference_price") == current_signal_row["close"]
        rebase(signal)
        if exact_confirmation_close:
            # Inverting an affine float can move a limit by an ulp, turning a
            # real opening fill into an intraday fill and changing stop timing.
            # Snap only an exact continuous confirmation close, never a wrong
            # strategy reference, to its corresponding original raw close.
            signal["reference_price"] = current_raw_row["close"]
        signal.update(signal_price_scale=scale, signal_price_offset=offset,
                      price_basis="current raw execution prices; signal analysis uses past-effective continuous prices")
    return converted


def exact_shares(value: float) -> int:
    integer = round(value)
    if not math.isclose(value, integer, rel_tol=0, abs_tol=1e-7):
        raise ValueError("Fractional bonus allocation requires an explicit securities allocation policy")
    return int(integer)


def apply_action(lots, orders, events, action, day, cash, benchmark_qty, benchmark_cash):
    """Apply a prepared event before matching the first observed ex-date bar."""
    ratio, dividend = action["bonus_ratio"], action["cash_per_share"]
    reference_cash, reference_bonus = action["reference_cash_per_share"], action["reference_bonus_ratio"]

    def rebase(value):
        return (value - reference_cash) / (1 + reference_bonus) if value > 0 else value

    # Validate integral allocations before mutating any position or instruction.
    lot_quantities = {lot["id"]: exact_shares(lot["quantity"] * (1 + ratio)) for lot in lots}
    sell_allocations = {}
    for order in orders:
        if order["status"] == "ACTIVE" and order["action"] == "sell":
            allocation = {identity: exact_shares(shares * (1 + ratio))
                          for identity, shares in order["lot_allocations"].items()}
            shares = exact_shares(order["quantity"] * (1 + ratio))
            if shares != sum(allocation.values()):
                raise ValueError("Corporate action sell allocation does not match order quantity")
            sell_allocations[order["id"]] = (shares, allocation)
    new_benchmark_qty = exact_shares(benchmark_qty * (1 + ratio))

    changes, payments = [], 0.0
    for lot in lots:
        old_quantity, old_stop = lot["quantity"], lot["stop_price"]
        paid = old_quantity * dividend
        payments += paid
        lot.setdefault("original_entry_quantity", old_quantity)
        lot["quantity"] = lot_quantities[lot["id"]]
        lot["stop_price"] = rebase(old_stop)
        lot["cash_dividends_received"] = lot.get("cash_dividends_received", 0.0) + paid
        # Historical cash outlay and paid entry fees must never be rescaled.
        changes.append({"lot_id": lot["id"], "before_quantity": old_quantity, "after_quantity": lot["quantity"],
                        "cash_dividend": paid, "entry_value": lot["entry_value"], "entry_cost": lot["entry_cost"],
                        "before_stop_price": old_stop, "after_stop_price": lot["stop_price"]})
    adjustments = []
    for order in orders:
        if order["status"] != "ACTIVE":
            continue
        before = {key: deepcopy(order.get(key)) for key in
                  ("quantity", "limit_price", "stop_price", "signal_reference_price", "lot_allocations")}
        if order["limit_price"] is not None:
            order["limit_price"] = rebase(order["limit_price"])
        order["stop_price"] = rebase(order["stop_price"])
        if order.get("signal_reference_price") is not None:
            order["signal_reference_price"] = rebase(order["signal_reference_price"])
        if order["action"] == "sell":
            order["quantity"], order["lot_allocations"] = sell_allocations[order["id"]]
        # New purchases retain the configured quantity; only owned shares receive bonuses.
        adjustments.append({"order_id": order["id"], "before": before,
                            "after": {key: deepcopy(order.get(key)) for key in before}})
    benchmark_dividend = benchmark_qty * dividend
    events.append({"date": day, "action": "corporate_action", "reason": "stock_distribution",
                   "ex_date": action["ex_date"], "record_date": action["record_date"], "bonus_ratio": ratio,
                   "cash_per_share": dividend, "price_factor": action["price_factor"],
                   "source_url": action.get("source_url"),
                   "reference_cash_per_share": reference_cash, "reference_bonus_ratio": reference_bonus,
                   "pay_date": action["pay_date"], "shares_listed_date": action["shares_listed_date"],
                   "lot_changes": changes, "order_adjustments": adjustments, "cash_dividend_total": payments,
                   "before_benchmark_quantity": benchmark_qty, "after_benchmark_quantity": new_benchmark_qty,
                   "benchmark_cash_dividend": benchmark_dividend,
                   "tax_convention": "cash dividends before personal tax; no personal holding-period tax estimate"})
    return cash + payments, new_benchmark_qty, benchmark_cash + benchmark_dividend
