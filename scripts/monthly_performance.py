"""Continuous-account monthly returns, with missing history kept visible.

This module consumes the research ledger's marked-to-market equity. It never
restarts the account at a month boundary, imputes an unavailable month, or
converts an observed short-period return into an annual return.
"""
from __future__ import annotations

from collections import Counter
import calendar
from datetime import date, timedelta
import math


def _months(start: str, end: str):
    cursor = date.fromisoformat(start).replace(day=1)
    final = date.fromisoformat(end)
    while cursor <= final:
        following = date(cursor.year + (cursor.month == 12), cursor.month % 12 + 1, 1)
        yield cursor.isoformat()[:7], max(cursor.isoformat(), start), min((following - timedelta(days=1)).isoformat(), end)
        cursor = following


def build_performance_period(result: dict, metadata: dict | None = None) -> dict:
    """Summarize observed returns without certifying the source's full calendar.

    Source boundary coverage is deliberately conservative: the source must
    extend to/before the requested first date and to/after its last date. This
    is necessary but not sufficient to prove all exchange sessions are present.
    Each requested calendar month is emitted, including unavailable months.
    """
    metadata = metadata or result.get("data_metadata") or {}
    curve = result.get("equity_curve") or []
    start = result["requested_start"]
    end = result.get("requested_end") or (curve[-1]["date"][:10] if curve else start)
    initial = float(result["assumptions"]["initial_cash"])
    first = str(metadata.get("first_date") or (curve[0]["date"] if curve else ""))[:10] or None
    last = str(metadata.get("last_date") or (curve[-1]["date"] if curve else ""))[:10] or None
    grouped = {}
    for point in curve:
        stamp = str(point["date"])
        if not start <= stamp[:10] <= end:
            raise ValueError("Equity observations must stay inside the requested research window")
        equity = float(point["equity"])
        if not math.isfinite(equity) or equity <= 0:
            raise ValueError("Monthly percentage returns require finite positive equity")
        grouped.setdefault(stamp[:7], []).append(point)

    monthly = []
    previous_equity, previous_stamp = initial, None
    previous_benchmark = initial
    have_observation, missing_after_observation = False, False
    for month, month_start, month_end in _months(start, end):
        points = grouped.get(month, [])
        if not points:
            monthly.append({"month": month, "requested_start": month_start, "requested_end": month_end,
                            "coverage_status": "unavailable", "bars": 0, "return_pct": None,
                            "begin_equity": None, "end_equity": None, "cash": None,
                            "quantity": None, "benchmark_return_pct": None})
            missing_after_observation = have_observation
            continue
        closing = points[-1]
        end_equity = float(closing["equity"])
        benchmark_equity = float(closing.get("benchmark_equity", initial))
        boundary_covered = bool(first and last and first <= month_start and last >= month_end)
        span_return = (end_equity / previous_equity - 1) * 100
        row = {"month": month, "requested_start": month_start, "requested_end": month_end,
               "coverage_status": "boundary_covered" if boundary_covered else "partial",
               "bars": len(points), "first_observation": points[0]["date"], "last_observation": closing["date"],
               "base_observation": previous_stamp or "initial_cash",
               "begin_equity": previous_equity, "end_equity": end_equity,
               "cash": closing.get("cash"), "quantity": closing.get("quantity"),
               "return_pct": None if missing_after_observation else span_return,
               "span_return_pct": span_return,
               "spans_missing_months": missing_after_observation,
               "benchmark_return_pct": None if missing_after_observation else (benchmark_equity / previous_benchmark - 1) * 100}
        monthly.append(row)
        previous_equity, previous_stamp = end_equity, closing["date"]
        previous_benchmark = benchmark_equity
        have_observation, missing_after_observation = True, False

    observed = (previous_equity / initial - 1) * 100 if curve else None
    compounded = 1.0
    for month in monthly:
        if month.get("span_return_pct") is not None:
            compounded *= 1 + month["span_return_pct"] / 100
    compounded = (compounded - 1) * 100 if curve else None
    missing = [item["month"] for item in monthly if item["coverage_status"] == "unavailable"]
    partial = [item["month"] for item in monthly if item["coverage_status"] == "partial"]
    complete = bool(curve and first and last and first <= start and last >= end and not missing and not partial)
    sources = metadata.get("source_metadata") or metadata
    yearly = []
    if start.endswith("-01"):
        for offset in range(0, len(monthly), 12):
            year_months = monthly[offset:offset + 12]
            if len(year_months) != 12:
                continue
            final_date = date.fromisoformat(year_months[-1]["requested_end"])
            complete_span = final_date.day == calendar.monthrange(final_date.year, final_date.month)[1]
            covered = complete_span and all(item["coverage_status"] == "boundary_covered" and item["return_pct"] is not None
                                           for item in year_months)
            available = [item for item in year_months if item.get("end_equity") is not None]
            yearly.append({"start_month": year_months[0]["month"], "end_month": year_months[-1]["month"],
                           "full_year_covered": covered,
                           "calendar_year_span_complete": complete_span,
                           "return_pct": (year_months[-1]["end_equity"] / year_months[0]["begin_equity"] - 1) * 100 if covered else None,
                           "available_months": len(available),
                           "account_model": "continuous_from_requested_start"})
    return {"requested_start": start, "requested_end": end,
            "observed_start": curve[0]["date"] if curve else None,
            "observed_end": curve[-1]["date"] if curve else None,
            "currency": "HKD" if result["code"].startswith("hk") else "CNY",
            "initial_cash": initial, "observed_return_pct": observed,
            "full_window_return_pct": observed if complete else None,
            "annualized_return_pct": None,
            "final_equity": previous_equity if curve else None,
            "max_drawdown_pct": result.get("metrics", {}).get("max_drawdown_pct"),
            "total_cost": result.get("metrics", {}).get("total_cost"),
            "history_coverage": {"source_first_date": first, "source_last_date": last,
                                 "boundary_and_month_coverage_complete": complete,
                                 "missing_months": missing, "partial_months": partial,
                                 "exchange_calendar_verified": False,
                                 "provider": sources.get("provider"), "adjustment": sources.get("adjustment"),
                                 "warmup_bars": result.get("counters", {}).get("warmup_bars"),
                                 "note": "首末及月份覆盖检查；未验证全部交易日/分钟是否缺失。短历史不补齐，不外推全年，不混合当地货币。"},
            "monthly_returns": monthly,
            "yearly_summary": yearly,
            "compounded_observed_months_return_pct": compounded,
            "month_chain_reconciles": (math.isclose(compounded, observed, rel_tol=1e-9, abs_tol=1e-8)
                                       if curve else None),
            "diagnostics": {"signals": dict(Counter(item.get("kind") or item.get("signal") for item in result.get("signals", []))),
                            "order_states": dict(Counter(item.get("status") for item in result.get("orders", []))),
                            "blocked_reasons": result.get("blocked_reasons", {}),
                            "waiting_reasons": result.get("waiting_reasons", {}),
                            "cancelled_reasons": result.get("cancelled_reasons", {}),
                            "closed_exit_reasons": dict(Counter(item.get("exit_reason") for item in result.get("trades", []))),
                            "open_lots": len(result.get("open_lots", []))},
            "return_convention": "期末权益/上期末权益-1；首个有效月以初始现金为基数。权益包含现金、按K收盘计价的未平仓和已扣成交成本。"}


def attach_performance_period(result: dict, metadata: dict | None = None) -> dict:
    result["performance_period"] = build_performance_period(result, metadata)
    return result


def build_independent_account_cohort(results: list[dict], codes: list[str]) -> dict:
    """Combine complete CNY subaccounts; funds remain independent throughout.

    All supplied results must share window, interval, fees and research variant.
    No missing instrument/month is filled with a zero-return account.
    """
    by_code = {result["code"]: result for result in results}
    missing_codes = [code for code in codes if code not in by_code]
    selected = [by_code[code] for code in codes if code in by_code]
    reports = [result.get("performance_period") or build_performance_period(result) for result in selected]
    currencies = {report["currency"] for report in reports}
    base = {"codes": codes, "currency": "CNY", "account_model": "independent_subaccounts",
            "description": "各股各自使用初始现金、独立下单及资金检查；此处仅合计同币种账户权益，资金不共享。",
            "eligible": False, "missing_codes": missing_codes,
            "incomplete_codes": [result["code"] for result, report in zip(selected, reports)
                                 if not report["history_coverage"]["boundary_and_month_coverage_complete"]]}
    if missing_codes or not selected or currencies != {"CNY"} or base["incomplete_codes"]:
        base["reason"] = "存在缺失结果、非人民币账户或历史未覆盖整个窗口；不合并成全年收益。"
        return base
    signatures = {(result["requested_start"], result.get("requested_end"), result.get("interval", "1d"),
                   result["mode"], result["assumptions"]["one_way_cost_bps"], result.get("research_variant"))
                  for result in selected}
    if len(signatures) != 1:
        raise ValueError("Cohort requires one identical research setting per code")
    initial = sum(report["initial_cash"] for report in reports)
    base.update(eligible=True, requested_start=reports[0]["requested_start"], requested_end=reports[0]["requested_end"],
                initial_cash=initial, subaccount_initial_cash={result["code"]: report["initial_cash"]
                                                            for result, report in zip(selected, reports)}, monthly_returns=[])
    base["full_year_window"] = bool(len(reports[0]["monthly_returns"]) == 12 and reports[0]["yearly_summary"]
                                    and reports[0]["yearly_summary"][0]["calendar_year_span_complete"])
    prior = initial
    for index, first_month in enumerate(reports[0]["monthly_returns"]):
        months = [report["monthly_returns"][index] for report in reports]
        if any(month["month"] != first_month["month"] or month["return_pct"] is None for month in months):
            raise ValueError("Cohort monthly accounts must have aligned, available months")
        equity = sum(month["end_equity"] for month in months)
        base["monthly_returns"].append({"month": first_month["month"], "begin_equity": prior,
                                        "end_equity": equity, "return_pct": (equity / prior - 1) * 100,
                                        "cash": sum(month["cash"] for month in months)})
        prior = equity
    base["final_equity"] = prior
    base["return_pct"] = (prior / initial - 1) * 100
    base["total_cost"] = sum(report["total_cost"] or 0 for report in reports)
    # A combined account is marked on the union of observed timestamps. At a
    # timestamp lacking a new quote for a member, its last observed equity is
    # carried. This is a portfolio valuation convention, not an invented bar.
    observations = {}
    for result in selected:
        for point in result["equity_curve"]:
            observations.setdefault(point["date"], {})[result["code"]] = point["equity"]
    latest = {result["code"]: report["initial_cash"] for result, report in zip(selected, reports)}
    peak, drawdown = initial, 0.0
    for stamp in sorted(observations):
        latest.update(observations[stamp])
        value = sum(latest.values())
        peak = max(peak, value)
        drawdown = max(drawdown, (peak - value) / peak * 100)
    base["max_drawdown_pct"] = drawdown
    base["marking_convention"] = "合计输入K收盘权益；个别股该时刻无新观测时沿用上次权益，不生成行情K线。"
    compounded = math.prod(1 + month["return_pct"] / 100 for month in base["monthly_returns"])
    base["month_chain_reconciles"] = math.isclose((compounded - 1) * 100, base["return_pct"], abs_tol=1e-8)
    return base
