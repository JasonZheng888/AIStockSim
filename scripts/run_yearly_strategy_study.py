"""Run a predeclared one/two-year old/new strategy study from saved bars.

No network, personal account, parameter search, or publishing is involved. All
configured combinations are retained, including losses and incomplete history.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
from pathlib import Path
import sys

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT))

from chan_strategy import analyze_chan
from chan_research import build_chan_research
from strategy_backtest import run_backtest
from scripts.fetch_backtest_data import DEFAULT_SYMBOLS
from scripts.monthly_performance import attach_performance_period, build_independent_account_cohort
from scripts.run_strategy_backtest import INTERVAL_LABELS, MODE_LABELS, render_report

VARIANTS = {
    "legacy": {"confirmation": "legacy", "entry_policy": "legacy", "buy_order_ttl_bars": None, "exit_reprice_bars": None},
    "corrected": {"confirmation": "retest", "entry_policy": "validated", "buy_order_ttl_bars": 2, "exit_reprice_bars": 1},
    "signal_only": {"confirmation": "retest", "entry_policy": "legacy", "buy_order_ttl_bars": None, "exit_reprice_bars": None},
    "entry_only": {"confirmation": "legacy", "entry_policy": "validated", "buy_order_ttl_bars": 2, "exit_reprice_bars": 1},
}
WINDOWS = {"2025-10-01": "近一年：2025-10 至 2026-09", "2024-10-01": "近两年：2024-10 至 2026-09"}


def _save(path, payload):
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--daily-data", type=Path, default=PROJECT / "build/backtest-data")
    parser.add_argument("--minute-data", type=Path, default=PROJECT / "build/minute-backtest-data")
    parser.add_argument("--output", type=Path, default=PROJECT / "reports/backtest/yearly-strategy-study")
    parser.add_argument("--end", default="2026-09-30")
    parser.add_argument("--starts", nargs="+", default=["2025-10-01", "2024-10-01"])
    parser.add_argument("--intervals", nargs="+", choices=list(INTERVAL_LABELS), default=list(INTERVAL_LABELS))
    parser.add_argument("--variants", nargs="+", choices=list(VARIANTS), default=["legacy", "corrected"])
    parser.add_argument("--modes", nargs="+", choices=list(MODE_LABELS), default=["first_second_third"])
    parser.add_argument("--costs", nargs="+", type=float, default=[15, 30])
    parser.add_argument("--initial-cash", type=float, default=500000)
    parser.add_argument("--symbols", nargs="+", default=DEFAULT_SYMBOLS)
    parser.add_argument("--cohort-symbols", nargs="+", default=[],
                        help="Optional subset of the requested A-share codes to aggregate")
    parser.add_argument("--order-quantity", type=int, help="Omitted uses each code's minimum verified lot")
    args = parser.parse_args()
    cohort_codes = list(dict.fromkeys(args.cohort_symbols))
    if any(code not in args.symbols or not code.startswith(("sh", "sz", "bj")) for code in cohort_codes):
        parser.error("--cohort-symbols must be A-share codes from --symbols")
    args.output.mkdir(parents=True, exist_ok=True)
    inputs = args.output / "inputs"
    inputs.mkdir(exist_ok=True)
    manifest = {"status": "running", "generated_at": datetime.now(timezone(timedelta(hours=8))).isoformat(timespec="seconds"),
                "settings": {"interval": "comparison", "start": min(args.starts), "end": args.end,
                             "starts": args.starts, "intervals": args.intervals, "modes": args.modes,
                             "costs_bps": args.costs, "initial_cash": args.initial_cash, "order_quantity": args.order_quantity,
                             "cohort_codes": cohort_codes,
                             "variants": {name: VARIANTS[name] for name in args.variants}},
                "study_notes": ["先规定规则和15/30bp成本，全部结果保留；不按收益选择策略参数。",
                                "近一年和近两年各自从50万当地币现金开始；同一窗口内账户连续，不每月重置。",
                                "各股使用可得到的前史预热；短历史无数据月份不置0，不外推全年，不拼接不同复权行情。",
                                "所选A股仅在所有成员均完整覆盖相同窗口时合计独立子账户权益，资金从不共享。"],
                "data_provider": "离线保存的已标记来源：日线缓存与独立分钟缓存",
                "source_sha256": {}, "symbols": {}, "results": [], "errors": []}
    for name in ("chan_strategy.py", "chan_research.py", "strategy_backtest.py", "trading_core/matching.py",
                 "trading_core/securities.py", "scripts/monthly_performance.py", "scripts/run_yearly_strategy_study.py"):
        path = PROJECT / name
        manifest["source_sha256"][name] = sha256(path.read_bytes()).hexdigest()
    _save(args.output / "study_plan.json", manifest)
    results = []
    for interval in args.intervals:
        directory = args.daily_data if interval == "1d" else args.minute_data / interval
        for code in args.symbols:
            try:
                payload = json.loads((directory / f"{code}.json").read_text(encoding="utf-8"))
                bars = [row for row in payload["klines"] if row["date"][:10] <= args.end]
                input_file = inputs / f"{code}-{interval}.json"
                _save(input_file, bars)
                metadata = dict(payload.get("metadata") or {})
                metadata.update(bars=len(bars), first_date=bars[0]["date"] if bars else None,
                                last_date=bars[-1]["date"] if bars else None,
                                input_file=str(input_file.relative_to(args.output)),
                                input_sha256=sha256(input_file.read_bytes()).hexdigest())
                manifest["symbols"][f"{code} · {INTERVAL_LABELS[interval]}"] = metadata
            except Exception as error:
                manifest["errors"].append({"code": code, "interval": interval, "phase": "input", "error": str(error)})
                continue
            for variant in args.variants:
                parameters = VARIANTS[variant]
                for mode in args.modes:
                    cache = {}
                    def cached_signal(prefix, mode=mode, confirmation=parameters["confirmation"]):
                        key = len(prefix)
                        if key not in cache:
                            response = analyze_chan(prefix, mode=mode, confirmation=confirmation)
                            cache[key] = {"status": response.get("status"), "signals": response.get("signals", [])}
                        return cache[key]
                    for start in args.starts:
                        try:
                            diagnostics = build_chan_research(bars, mode=mode, start=start, end=args.end,
                                                              interval=interval, confirmation=parameters["confirmation"])
                        except Exception as error:
                            manifest["errors"].append({"code": code, "interval": interval, "variant": variant,
                                                       "start": start, "phase": "diagnostics", "error": str(error)})
                            continue
                        for cost in args.costs:
                            identity = f"{code}-{interval}-{variant}-{mode}-{start}-{cost:g}bp"
                            print(f"Running {identity}", flush=True)
                            try:
                                result = run_backtest(bars, code, mode=mode, start=start, end=args.end, interval=interval,
                                                      initial_cash=args.initial_cash, cost_bps=cost, signal_fn=cached_signal,
                                                      order_quantity=args.order_quantity, **parameters)
                                result.update(data_metadata=metadata, strategy_diagnostics=diagnostics,
                                              research_variant=variant, window_label=WINDOWS.get(start, f"{start} 至 {args.end}"))
                                attach_performance_period(result, metadata)
                                path = args.output / f"{identity}.json"
                                _save(path, result)
                                manifest["results"].append({"file": path.name, "sha256": sha256(path.read_bytes()).hexdigest()})
                                results.append(result)
                                performance = result["performance_period"]
                                complete = performance["full_window_return_pct"]
                                print(f"  entries={result['counters']['entries']} actual_return={performance['observed_return_pct']} full_window_return={complete}", flush=True)
                            except Exception as error:
                                manifest["errors"].append({"identity": identity, "phase": "backtest", "error": str(error)})
                                print(f"  ERROR {error}", flush=True)
                        _save(args.output / "manifest.json", manifest)
    cohorts = []
    for interval in (args.intervals if cohort_codes else []):
        for variant in args.variants:
            for mode in args.modes:
                for start in args.starts:
                    for cost in args.costs:
                        members = [result for result in results if result["interval"] == interval and result["research_variant"] == variant
                                   and result["mode"] == mode and result["requested_start"] == start
                                   and result["assumptions"]["one_way_cost_bps"] == cost and result["code"] in cohort_codes]
                        cohort = build_independent_account_cohort(members, cohort_codes)
                        cohort.update(interval=interval, research_variant=variant, mode=mode, cost_bps=cost,
                                      window_label=WINDOWS.get(start, f"{start} 至 {args.end}"))
                        cohorts.append(cohort)
    manifest["independent_account_cohorts"] = cohorts
    manifest["status"] = "completed_with_errors" if manifest["errors"] else "completed"
    manifest["completed_at"] = datetime.now(timezone(timedelta(hours=8))).isoformat(timespec="seconds")
    _save(args.output / "manifest.json", manifest)
    _save(args.output / "summary.json", [{key: value for key, value in result.items()
                                          if key not in ("equity_curve", "trades", "signals", "orders", "events", "strategy_diagnostics")}
                                         for result in results])
    _save(args.output / "cny-account-cohorts.json", cohorts)
    report = args.output / "近一年及两年逐月策略研究.html"
    render_report(manifest, results, report, min(args.starts), include_execution_details=False)
    render_report(manifest, results, args.output / "完整成交与结构审计.html", min(args.starts))
    print(f"Report: {report}", flush=True)
    return 1 if manifest["errors"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
