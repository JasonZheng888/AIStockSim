"""Rebuild monthly summaries/HTML from completed fills without rerunning trades.

The execution study's original source hashes and study_plan remain untouched.
Every refreshed result's prior/new checksum and the report generator version
are recorded separately as a postprocessing operation.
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

from scripts.monthly_performance import attach_performance_period, build_independent_account_cohort
from scripts.run_strategy_backtest import render_report
from scripts.run_yearly_strategy_study import WINDOWS


def _save(path, payload):
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def refresh(directory: Path, coverage_audit: Path | None = None) -> Path:
    manifest_path = directory / "manifest.json"
    operation = {"kind": "monthly_summaries_and_html_refresh", "trade_replay": False,
                 "generated_at": datetime.now(timezone(timedelta(hours=8))).isoformat(timespec="seconds"),
                 "input_manifest_sha256": sha256(manifest_path.read_bytes()).hexdigest(), "source_sha256": {},
                 "results": []}
    for name in ("scripts/monthly_performance.py", "scripts/run_strategy_backtest.py", "scripts/refresh_yearly_report.py"):
        operation["source_sha256"][name] = sha256((PROJECT / name).read_bytes()).hexdigest()
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    results = []
    for item in manifest["results"]:
        path = directory / item["file"]
        before = sha256(path.read_bytes()).hexdigest()
        result = json.loads(path.read_text(encoding="utf-8"))
        numeric_before = json.dumps({key: result[key] for key in ("metrics", "equity_curve", "trades", "orders", "events", "counters")}, sort_keys=True)
        attach_performance_period(result, result.get("data_metadata"))
        numeric_after = json.dumps({key: result[key] for key in ("metrics", "equity_curve", "trades", "orders", "events", "counters")}, sort_keys=True)
        if numeric_before != numeric_after:
            raise AssertionError("Summary refresh must not alter execution records")
        _save(path, result)
        after = sha256(path.read_bytes()).hexdigest()
        item["sha256"] = after
        operation["results"].append({"file": path.name, "before_sha256": before, "after_sha256": after,
                                     "execution_records_unchanged": True})
        results.append(result)
    settings = manifest["settings"]
    prior_cohorts = manifest.get("independent_account_cohorts", [])
    prior_codes = prior_cohorts[0].get("codes", []) if prior_cohorts else []
    cohort_codes = settings.get("cohort_codes", prior_codes)
    cohorts = []
    for interval in (settings["intervals"] if cohort_codes else []):
        for variant in settings["variants"]:
            for mode in settings["modes"]:
                for start in settings["starts"]:
                    for cost in settings["costs_bps"]:
                        members = [result for result in results if result["interval"] == interval and result["research_variant"] == variant
                                   and result["mode"] == mode and result["requested_start"] == start
                                   and result["assumptions"]["one_way_cost_bps"] == cost and result["code"] in cohort_codes]
                        cohort = build_independent_account_cohort(members, cohort_codes)
                        cohort.update(interval=interval, research_variant=variant, mode=mode, cost_bps=cost,
                                      window_label=WINDOWS.get(start, f"{start} 至 {settings['end']}"))
                        cohorts.append(cohort)
    manifest["independent_account_cohorts"] = cohorts
    manifest["report_source_sha256"] = operation["source_sha256"]
    if coverage_audit is not None and coverage_audit.is_file():
        audit = json.loads(coverage_audit.read_text(encoding="utf-8"))
        _save(directory / "coverage-audit.json", audit)
        manifest["independent_coverage_audit"] = audit
        manifest["coverage_audit_sha256"] = sha256((directory / "coverage-audit.json").read_bytes()).hexdigest()
    _save(directory / "summary.json", [{key: value for key, value in result.items()
                                       if key not in ("equity_curve", "trades", "signals", "orders", "events", "strategy_diagnostics")}
                                      for result in results])
    cohort_file = "cny-account-cohorts.json" if "cohort_codes" in settings else "five-old-a-share-cohorts.json"
    _save(directory / cohort_file, cohorts)
    _save(manifest_path, manifest)
    report = directory / "近一年及两年逐月策略研究.html"
    render_report(manifest, results, report, min(settings["starts"]), include_execution_details=False)
    detailed_report = directory / "完整成交与结构审计.html"
    render_report(manifest, results, detailed_report, min(settings["starts"]))
    operation["output_manifest_sha256"] = sha256(manifest_path.read_bytes()).hexdigest()
    operation["output_report_sha256"] = sha256(report.read_bytes()).hexdigest()
    operation["output_detailed_report_sha256"] = sha256(detailed_report.read_bytes()).hexdigest()
    postprocess_path = directory / "postprocess_manifest.json"
    history = json.loads(postprocess_path.read_text(encoding="utf-8")) if postprocess_path.is_file() else {"operations": []}
    # Keep an earlier caller's independent metadata correction record intact.
    if "operations" not in history:
        history = {"prior_metadata_correction": history, "operations": []}
    history["operations"].append(operation)
    _save(postprocess_path, history)
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--coverage-audit", type=Path, default=PROJECT / "build/research-4.0.2-data/coverage-audit.json")
    args = parser.parse_args()
    print(refresh(args.output, args.coverage_audit), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
