"""Replay cached daily/minute bars into auditable JSON and a Chinese HTML report."""
from __future__ import annotations

import argparse
from bisect import bisect_right
from copy import deepcopy
from hashlib import sha256
from datetime import datetime, timedelta, timezone
import html
import json
from pathlib import Path
import sys

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT))

from strategy_backtest import run_backtest
from scripts.fetch_backtest_data import DEFAULT_SYMBOLS
from scripts.monthly_performance import attach_performance_period, build_performance_period

MODE_LABELS = {"third_buy": "仅三买", "second_third": "二买 + 三买", "first_second_third": "一买 + 二买 + 三买"}
INTERVAL_LABELS = {"1d": "日线", "5m": "5 分钟", "30m": "30 分钟", "60m": "60 分钟"}
MODEL_LABELS = {"stroke_proxy": "笔结构代理", "recursive_completed_subset": "已完成走势递归研究子集"}
COMPLETION_LABELS = {"first_completed_return": "首次完整回试分解（修订）",
                     "preserve_trend": "趋势延续分解（旧对照）"}
VARIANT_LABELS = {"legacy": "原规则", "corrected": "修正规则", "signal_only": "仅修正确认", "entry_only": "仅修正委托"}
REASONS = {
    "no_volume": "当日无成交量，委托继续等待",
    "insufficient_cash_for_requested_quantity": "资金不足填写股数，保留原股数等待",
    "limit_not_reached": "未到委托限价，继续等待",
    "max_active_orders_per_symbol": "同股活动委托已达 3 笔",
    "no_next_session_in_dataset": "数据到期末，尚无下一根 K 线；委托仍有效",
    "no_unreserved_position_to_exit": "没有未冻结的策略持仓可卖",
    "reference_not_confirmation_close": "信号参考价不是确认收盘价",
    "signal_not_confirmed_on_current_bar": "确认日期与当前回放日期不符",
    "invalid_signal": "信号方向无效",
    "structure_stop": "该买入批次局部保护价失守退出",
    "structure_stop_at_close": "K内新成交持仓在收盘确认局部保护价失守",
    "stop_deferred_by_cn_t_plus_1": "先前已触发局部保护价退出，待可卖后执行",
    "buy_setup_invalidated": "成交前/等待期间买点保护价失守，撤买单",
    "buy_order_expired": "买单超过允许成交K根数，撤单",
    "signal_confirmation_not_eligible": "信号尚未到可执行日期",
    "insufficient_sellable_quantity_t_plus_1": "可卖股数不足或 A 股 T+1，继续等待",
    "insufficient_data": "历史较少，等待结构形成", "forming_structure": "正在形成严格笔结构",
    "observing": "已有中枢，等待新的确认点", "confirmed": "当日出现确认点",
    "data_error": "数据或策略模式异常", "unspecified": "未提供结构状态",
    "first_buy": "一买代理", "second_buy": "二买代理", "third_buy": "三买代理",
    "first_sell": "一卖代理", "second_sell": "二卖代理", "third_sell": "三卖代理",
    "range_divergence_sell": "盘整背驰退出", "filled": "已成交", "order_submitted": "委托已派发",
    "entry_order": "买入委托", "exit_order": "卖出委托", "buy": "买入成交", "sell": "卖出成交",
    "wait": "等待成交", "blocked": "未派发", "defer_exit": "退出等待", "ACTIVE": "活动中", "FILLED": "已成交",
    "open": "该 K 开盘", "intraday": "该 K 内限价触达", "stop": "局部保护价退出",
    "CANCELLED": "已撤销", "cancel": "撤单",
}


def label(value):
    value = str(value or "—")
    if value.startswith("active_waiting: "):
        return "活动委托：" + label(value.removeprefix("active_waiting: "))
    return REASONS.get(value, value)


def h(value):
    return html.escape(str(value if value is not None else "—"))


def number(value, digits=2):
    return "—" if value is None else f"{value:,.{digits}f}"


def table(headers, rows):
    return "<div class='scroll'><table><thead><tr>" + "".join(f"<th>{h(item)}</th>" for item in headers) + "</tr></thead><tbody>" + "".join("<tr>" + "".join(f"<td>{h(item)}</td>" for item in row) + "</tr>" for row in rows) + "</tbody></table></div>"


def symbol_label(record):
    from corporate_action_catalog import NAMES
    code = record.get("code", record.get("symbol", ""))
    name = record.get("name") or NAMES.get(code)
    return f"{code} {name}" if name and name != code else code


def period_label(record):
    """One shared label for signal cadence versus immutable execution input."""
    signal = record.get("signal_interval", record.get("interval", "1d"))
    execution = record.get("execution_interval", record.get("interval", "1d"))
    a, b = INTERVAL_LABELS.get(signal, signal), INTERVAL_LABELS.get(execution, execution)
    return a if signal == execution else f"{a}信号 / {b}执行"


def model_label(record):
    model = record.get("model") or (record.get("assumptions") or {}).get("model") or "stroke_proxy"
    title = MODEL_LABELS.get(model, model)
    policy = record.get("completion_policy") or (record.get("assumptions") or {}).get("completion_policy")
    return title + " / " + COMPLETION_LABELS[policy] if model == "recursive_completed_subset" and policy in COMPLETION_LABELS else title


def native_journal_signal_fn(analysis, signal_bars):
    """Immutable native confirmation journal; expose only the current close.

    Price fields remain in the past-effective continuous signal basis. The
    raw ledger translates them once at the execution observation. Never feed
    a final, mutable snapshot or an earlier pivot as its confirmation time.
    """
    by_time = {}
    observed = tuple(row["date"] for row in signal_bars)
    allowed = set(observed)
    for event in deepcopy(analysis.get("signal_history", analysis.get("signals", []))):
        stamp = event.get("confirmed_date")
        if stamp not in allowed:
            raise ValueError("Native signal journal confirmation is outside completed signal bars")
        by_time.setdefault(stamp, []).append(event)
    centers = [e["confirmed_date"] for e in analysis.get("center_history", [])]
    first_center = min(centers, default=None)
    def signal_fn(prefix, mode):
        stamp = prefix[-1]["date"]
        events = deepcopy(by_time.get(stamp, []))
        status = (events[-1].get("status", "confirmed") if events else
                  "insufficient_data" if bisect_right(observed, stamp) < 3 else
                  "observing" if first_center and first_center <= stamp else "forming_structure")
        return {"signals": events, "status": status}
    return signal_fn


def render_report(manifest, results, destination: Path, start: str, *, include_execution_details: bool = True) -> None:
    now = datetime.now(timezone(timedelta(hours=8))).isoformat(timespec="seconds")
    pieces = ["""<!doctype html><html lang='zh-CN'><meta charset='utf-8'><meta name='viewport' content='width=device-width,initial-scale=1'>
<title>AIStockSim 日线策略研究</title><style>
:root{color-scheme:light}body{font:15px/1.7 'Microsoft YaHei',sans-serif;background:#f3f5f8;color:#172337;margin:0}main{max-width:1440px;margin:auto;padding:32px}h1{font-size:28px}h2{margin-top:32px}.card,details{background:white;border:1px solid #dce2eb;border-radius:10px;padding:20px;margin:16px 0}.note{background:#fff6de;border-left:4px solid #e9ad31;padding:16px}.scroll{overflow:auto}table{border-collapse:collapse;width:100%;font-size:13px}th,td{border-bottom:1px solid #e3e7ee;padding:9px 10px;text-align:left;white-space:nowrap}th{background:#eef2f7}summary{cursor:pointer;font-weight:bold}small{color:#52627b}svg{width:100%;height:220px;background:#fbfcff;border:1px solid #e5eaf1}.wrap{white-space:normal} @media print{body{background:white}main{padding:0}}</style><main>
<h1>AIStockSim · 日线笔结构代理策略研究</h1>
<p>按输入 K 重放确认事件，展示信号 → 委托 → 等待、撤销或成交。持仓后可以继续买入，股数明确填写；委托规则见各结果参数。</p>"""]
    end = (manifest.get("settings") or {}).get("end") or next((result.get("requested_end") for result in results if result.get("requested_end")), None)
    settings = manifest.get("settings") or {}
    interval = settings.get("interval", results[0].get("signal_interval",results[0].get("interval", "1d")) if results else "1d")
    execution = settings.get("execution_interval", results[0].get("execution_interval",results[0].get("interval","1d")) if results else interval)
    period = "多周期对照" if interval == "comparison" else period_label({"signal_interval":interval,"execution_interval":execution})
    pieces[0] = pieces[0].replace("日线", period)
    models = {result.get("model", result.get("assumptions", {}).get("model", "stroke_proxy")) for result in results} or {settings.get("model","stroke_proxy")}
    heading_model = MODEL_LABELS.get(next(iter(models)), "研究模型") if len(models)==1 else "多模型对照"
    pieces[0] = pieces[0].replace("笔结构代理", heading_model)
    pieces.append(f"<p><small>生成：{h(now)} · 请求区间：{h(start)} 至 {h(end or '缓存末日')} · 数据：{h(manifest.get('data_provider', '本地日 K 缓存'))}</small></p>")
    status = manifest.get("status", "completed")
    status_name = {"running": "进行中", "completed": "已完成", "cancelled": "已取消，仅显示已完成部分",
                   "failed": "失败，仅显示已完成部分", "completed_with_errors": "部分结果失败"}.get(status, status)
    pieces.append(f"<p>研究任务：{h(status_name)} · 结果组合数：{len(results)}</p>")
    if "recursive_completed_subset" in models:
        policies = {result.get("assumptions", {}).get("completion_policy") for result in results
                    if result.get("model", result.get("assumptions", {}).get("model")) == "recursive_completed_subset"}
        policies.discard(None)
        if not policies and settings.get("completion_policy"):
            policies.add(settings["completion_policy"])
        pieces.append("<p>递归分解：" + "、".join(h(COMPLETION_LABELS.get(value, value)) for value in sorted(policies)) +
                      "。两种分解分别递归；趋势观察不重复进入上级供给，也不直接触发委托。</p>")
    if manifest.get("error"):
        pieces.append(f"<div class='note'>{h(manifest['error'])}</div>")
    if manifest.get("errors"):
        pieces.append("<div class='note'>未完成组合：" + h(json.dumps(manifest["errors"], ensure_ascii=False)) + "</div>")
    pieces.append("<div class='note'>这是独立研究账本，不会操作当前模拟账户。每个股票使用独立的当地货币账户，收益不能相加。价格来源、复权口径和实际可用区间见下表。</div>")
    action_notes = []
    for code, metadata in manifest.get("symbols", {}).items():
        warnings = metadata.get("corporate_action_warnings", [])
        if warnings or metadata.get("corporate_actions"):
            action_notes.append([symbol_label({"code": code, "name": metadata.get("name")}),
                                 len(metadata.get("corporate_actions", [])), "；".join(warnings) or
                                 "原价成交，已生效分派连续信号价格；现金红利为个人所得税前。"])
    if action_notes:
        pieces.append("<div class='card'><h2>分红送转与价格口径</h2>" +
                      table(["股票", "本输入内公司行动数", "适用范围与限制"], action_notes) + "</div>")
    if not include_execution_details:
        pieces.append("<p>本页集中展示逐月收益与覆盖。逐笔委托、候选确认、成交及结构状态另见<a href='完整成交与结构审计.html'>完整成交与结构审计</a>；所有组合JSON和原始输入仍保留。</p>")
    pieces.append("""<div class='card'><h2>本次执行口径</h2><ul>
<li>策略只接收截至当日收盘的历史前缀；确认信号最早在下一根日 K 执行。先处理已有委托，再评估当日收盘的新信号。</li>
<li>每笔使用下表列出的明确股数，不按仓位比例或风险预算缩小；已有持仓允许加买。同股买卖活动委托合计最多 3 笔。</li>
<li>逐笔保留委托价格、有效期、成交前复核与撤销原因。原规则与修正规则的限价、入场检查及买单有效期分别列在结果参数中，不按回测收益选择参数。</li>
<li>研究账本不预冻结买单资金，在实际成交时按完整股数及成本检查现金；实时账本提交买单时按限价及成本冻结资金，所以两者不是历史账户逐笔复刻。</li>
<li>修正买单有效期按首根可执行K起的正成交量K根数计，零量K不消耗；普通卖单重新报价间隔按输入K根数计，只在有量K更新。局部保护价退出因T+1延后时保留退出意图，不因委托到期遗忘。</li>
<li>所有买卖点按信号方向执行，一卖、二卖、三卖和盘整背驰退出均可卖出策略持仓。各买入批次局部保护价退出继续生效，不能解释成整个缠论反转理论失效；A 股执行 T+1，港股可当日卖出。</li>
<li>日内高低点顺序未知：日内卖出所得不用于当日另一笔日内买入；刚在日内限价成交的批次只以该日收盘判定止损，避免使用买入前的最低价。跨日委托按先提交先处理。</li>
<li>成本为下表列出的单边成交金额费率。基准在区间首次有成交量日，按同一填写股数一次买入持有；资金不足则保留现金，期末不强行平仓。</li>
<li>一、二、三买卖点均为日线笔结构近似；尚未实现递归线段中枢和多级别联立。CAN SLIM 是另一个体系，不是“缠”的英文名。</li></ul></div>""")
    if interval != "1d":
        pieces[-1] = (pieces[-1]
            .replace("截至当日收盘", "截至当前已结束 K 收盘")
            .replace("评估当日收盘", "评估当前已结束 K 收盘")
            .replace("首个可执行日的开盘价", "首根可执行 K 的开盘价")
            .replace("逐日记录", "逐 K 记录")
            .replace("区间首次有成交量日", "区间首根有成交量 K")
            .replace("日内高低点顺序未知", "单根 K 的高低点顺序未知")
            .replace("日内卖出所得不用于当日另一笔日内买入", "同根 K 内卖出所得不倒用于该根 K 的另一笔限价买入，下一根 K 可以使用已获得的现金")
            .replace("刚在日内限价成交的批次只以该日收盘判定止损", "刚在 K 内限价成交的批次只以该根 K 收盘判定失效")
            .replace("日 K", "输入 K").replace("日线", period))
        pieces.append("<p>分钟信号在已完成的信号K线收盘确认，最早在下一根执行K线执行。信号周期与执行周期分别列出；GUI分钟回测统一原价5分钟撮合，CLI默认same保留旧命令，可显式选5m。A股可卖量按交易日期判T+1；成交时间列表示执行K线结束标签，open表示该执行K开盘。30/60分钟不是缠论递归级别。</p>")
    if models != {"stroke_proxy"}:
        pieces = [p.replace("<li>一、二、三买卖点均为", "<li>笔结构代理模型中的一、二、三买卖点均为") for p in pieces]
        pieces.append("<div class='note'>模型须分别阅读：笔结构代理使用所选legacy/retest确认；已完成走势递归研究子集使用实际completed_lower_type确认，先由已锁线段提供基础原子，再由已完成下级走势构建递归中枢和首次回试。这是保守、有限精度的研究分解，并非完整缠论所有走势的唯一分解。未完成走势不能冒充已完成回试。各结果参数记录实际模型与范围。</div>")
    data_rows = []
    for code, item in manifest.get("symbols", {}).items():
        quality = item.get("quality", {})
        source = item.get("source_metadata") or item
        notes = []
        if quality.get("short_history_under_250_bars"):
            notes.append("不足 250 根")
        if quality.get("invalid_rows"):
            notes.append(f"无效 {len(quality['invalid_rows'])} 根；保留最后异常后的连续段")
        if item.get("coverage_warning"):
            notes.append(str(item["coverage_warning"]))
        warnings = source.get("warnings") or []
        notes.extend([str(warnings)] if isinstance(warnings, str) else map(str, warnings))
        data_rows.append([code, item.get("name", code), item.get("bars", "—"), item.get("first_date", "—"),
                          item.get("last_date", "—"), source.get("provider", "本地缓存"),
                          {"none": "原始不复权", "qfq": "前复权", "forward_adjusted": "前复权"}.get(source.get("adjustment"), source.get("adjustment", "缓存记录")),
                          item.get("error") or "；".join(notes) or "通过 OHLC 与时间校验"])
    pieces.append("<h2>数据范围</h2>" + table(["代码", "当前名称", "K 线数（含预热）", "最早", "最晚", "来源", "复权", "数据说明"], data_rows))
    coverage_audit = manifest.get("independent_coverage_audit") or {}
    if coverage_audit.get("series"):
        audit_rows = []
        for item in coverage_audit["series"]:
            for window, coverage in item.get("windows", {}).items():
                audit_rows.append([item["code"], INTERVAL_LABELS.get(item["interval"], item["interval"]),
                                   "近一年" if window == "1y" else "近两年" if window == "2y" else window,
                                   coverage.get("bars"), coverage.get("warmup_bars"), coverage.get("complete_months"),
                                   coverage.get("partial_months"), coverage.get("unavailable_months"),
                                   len(coverage.get("missing_same_symbol_daily_dates", []))])
        pieces.append("<h2>独立数据覆盖交叉检查</h2><p>对照同股日线日期和已核验的分钟时段网格。下表的完整月指通过本地缓存交叉检查；各来源共同缺失仍可能漏检，未冒称交易所认证。逐月检查、预热、异常时段和来源SHA保留在coverage-audit.json。</p>" +
                      table(["代码", "周期", "窗口", "回测K数", "窗口前预热K数", "缓存参照完整月", "部分月", "缺失月", "缺失参照交易日"], audit_rows))
    cohort_rows = []
    for cohort in manifest.get("independent_account_cohorts", []):
        cohort_rows.append([cohort.get("window_label", "—"), INTERVAL_LABELS.get(cohort.get("interval"), cohort.get("interval", "—")),
                            VARIANT_LABELS.get(cohort.get("research_variant"), cohort.get("research_variant", "—")),
                            MODE_LABELS.get(cohort.get("mode"), cohort.get("mode", "—")),
                            cohort.get("cost_bps", "—"), number(cohort.get("initial_cash")),
                            "可合计" if cohort.get("eligible") else "不可合计：历史不完整",
                            number(cohort.get("return_pct")) + "%" if cohort.get("eligible") else "—",
                            number(cohort.get("max_drawdown_pct")) + "%" if cohort.get("eligible") else "—"])
    if cohort_rows:
        pieces.append("<h2>A 股独立账户合计</h2><p>各股使用独立资金。只有所选标的均覆盖整个窗口和全部月份才合计，港股结果单独列出。</p>" +
                      table(["窗口", "周期", "规则", "买点模式", "成本 bp", "合计初始资金", "覆盖", "窗口收益", "K收盘最大回撤"], cohort_rows))
        annual_cohorts = [cohort for cohort in manifest.get("independent_account_cohorts", [])
                          if cohort.get("eligible") and cohort.get("full_year_window")]
        if annual_cohorts:
            matrix_headers = ["周期", "规则", "买点模式", "成本 bp"] + [item["month"] for item in annual_cohorts[0]["monthly_returns"]] + ["全年复乘收益"]
            matrix_rows = [[INTERVAL_LABELS.get(cohort.get("interval"), "—"), VARIANT_LABELS.get(cohort.get("research_variant"), "—"),
                            MODE_LABELS.get(cohort.get("mode"), "—"), cohort.get("cost_bps")] +
                           [number(item["return_pct"]) + "%" for item in cohort["monthly_returns"]] + [number(cohort["return_pct"]) + "%"]
                           for cohort in annual_cohorts]
            pieces.append("<h3>近一年 · 五股连续账户月收益对照</h3>" + table(matrix_headers, matrix_rows))
        for cohort in manifest.get("independent_account_cohorts", []):
            if not cohort.get("eligible"):
                continue
            pieces.append(f"<details><summary>五股合计 · {h(cohort.get('window_label'))} · {h(INTERVAL_LABELS.get(cohort.get('interval'), '—'))} · {h(VARIANT_LABELS.get(cohort.get('research_variant'), '—'))} · {h(MODE_LABELS.get(cohort.get('mode'), '—'))} · {h(cohort.get('cost_bps'))} bp</summary>" +
                          table(["月份", "月初权益", "月末权益", "月收益", "月末现金"],
                                [[item["month"], number(item["begin_equity"]), number(item["end_equity"]), number(item["return_pct"]) + "%", number(item["cash"])]
                                 for item in cohort["monthly_returns"]]) + "</details>")
    performance_rows = []
    for result in results:
        performance = result.get("performance_period") or build_performance_period(result)
        coverage = performance["history_coverage"]
        performance_rows.append([symbol_label(result), period_label(result), model_label(result),
                                 result.get("window_label") or f"{performance['requested_start']} 至 {performance['requested_end']}",
                                 VARIANT_LABELS.get(result.get("research_variant"), "当前规则"), MODE_LABELS.get(result["mode"], result["mode"]),
                                 result["assumptions"]["one_way_cost_bps"],
                                 performance["currency"], "首末与月份均覆盖" if coverage["boundary_and_month_coverage_complete"] else "历史不完整，仅实际区间",
                                 number(performance["full_window_return_pct"]) + "%" if performance["full_window_return_pct"] is not None else "—",
                                 number(performance["observed_return_pct"]) + "%" if performance["observed_return_pct"] is not None else "—",
                                 number(performance["max_drawdown_pct"]) + "%", f"{performance['observed_start']} 至 {performance['observed_end']}"])
    pieces.append("<h2>连续账户 · 窗口收益与历史覆盖</h2><p>月收益=(本月末权益/上月末权益−1)，首个有效月以初始现金为基数；月末保留现金、未平仓及已扣成本，不每月重置账户。全年或两年收益用整个窗口的期末权益计算，不把月收益相加。缺失月份不记为0，不把短历史收益年化；首末和月份覆盖不等于已经核验所有交易日与分钟完整。</p>" +
                  table(["代码", "信号 / 执行周期", "模型", "窗口", "规则", "买点模式", "成本 bp", "币种", "历史覆盖", "完整窗口收益", "实际可用区间收益", "最大回撤", "实际计价区间"], performance_rows))
    research_seen = set()
    research_rows, research_details = [], []
    for result in results:
        research = result.get("strategy_diagnostics")
        key = (symbol_label(result), result.get("signal_interval",result.get("interval", "1d")),
               result.get("execution_interval",result.get("interval","1d")),result.get("model","stroke_proxy"),
               result["mode"], result.get("requested_start"), result.get("research_variant"))
        if not research or key in research_seen:
            continue
        research_seen.add(key)
        structure, signals = research["structures"], research["signals"]
        counts = signals["by_kind"]
        research_rows.append([symbol_label(result), period_label(result), model_label(result), MODE_LABELS.get(result["mode"], result["mode"]),
                              structure["locked_strokes"], structure["center_count"],
                              counts["first_buy"], counts["second_buy"], counts["third_buy"],
                              signals["confirmation_lag_bars"]["median"]])
        research_details.append(f"<details><summary>{h(symbol_label(result))} · {h(period_label(result))} · {h(model_label(result))} · {h(MODE_LABELS.get(result['mode'], result['mode']))} · 结构诊断</summary>")
        research_details.append(f"<p>截至 {h(research['latest']['bar_date'])}：{h(research['latest']['reason'])}</p>")
        research_details.append("<ul>" + "".join(f"<li>{h(note['message'])}</li>" for note in research["diagnostics"]) + "</ul>")
        candidates = research.get("candidates") or {}
        if candidates:
            research_details.append(f"<p>窗口内原结构买入候选 {h(candidates.get('total', 0))} 个；窗口内确认状态变动 {h(json.dumps(candidates.get('transition_counts', {}), ensure_ascii=False))}。候选不是委托；预热期间候选可能在本窗口确认。</p>")
            research_details.append("<h3>候选确认与失效</h3>" + table(["状态时刻", "状态", "原候选/确认明细"],
                [[event.get("confirmed_date"), event.get("status"), json.dumps(event, ensure_ascii=False)]
                 for event in candidates.get("transitions", [])]))
        research_details.append("<h3>极值与确认时刻</h3>" + table(["类型", "结构极值时刻", "实际确认时刻", "间隔输入 K 数"],
            [[label(event["kind"]), event.get("pivot_date"), event["confirmed_date"], event.get("confirmation_lag_bars")]
             for event in signals["events"]]))
        research_details.append("</details>")
    if research_rows:
        pieces.append("<h2>买点数量与结构诊断</h2><p>这些是确认事件统计，与委托是否成交分开。确认间隔按输入 K 根数计，不按日历天数计，也不包含此前成笔、成中枢及等待回试的全部时间；更多信号不代表更高收益。</p>" +
                      table(["代码", "信号 / 执行周期", "模型", "模式", "锁定笔", "中枢数", "一买", "二买", "三买", "确认间隔中位数"], research_rows))
        if include_execution_details:
            pieces.extend(research_details)
    summary_rows = []
    for result in results:
        count, metric = result["counters"], result["metrics"]
        summary_rows.append([symbol_label(result), period_label(result), model_label(result), result.get("window_label") or result["requested_start"],
                             VARIANT_LABELS.get(result.get("research_variant"), "当前规则"), MODE_LABELS.get(result["mode"], result["mode"]), number(result["assumptions"]["initial_cash"]), result["assumptions"]["order_quantity"],
                             result["assumptions"]["one_way_cost_bps"], count["buy_signals"], count["sell_signals"], count["entries"],
                             count["closed_trades"], count["open_positions"], count["active_orders"], count.get("cancelled_orders", 0), number(metric["return_pct"]) + "%",
                             number(result["benchmark"]["return_pct"]) + "%", number(metric["max_drawdown_pct"]) + "%"])
    pieces.append("<h2>策略模式与成本对比</h2>" + table(["代码", "信号 / 执行周期", "模型", "窗口", "规则", "模式", "初始资金", "每笔股数", "成本 bp", "买信号", "卖信号", "买入成交", "平仓批次", "持仓批次", "等待委托", "撤销委托", "账户收益", "同股数买持基准", "收盘权益最大回撤"], summary_rows))
    pieces.append("<p>收益以各结果 JSON 中的 initial_cash 为分母，保留现金；平仓按买入批次统计，同一次卖出可包含多个批次。零成交仍保留信号和委托明细。</p>")
    for result in results:
        title = f"{symbol_label(result)} · {period_label(result)} · {model_label(result)} · {MODE_LABELS.get(result['mode'], result['mode'])} · {result.get('window_label') or result['requested_start']} · {VARIANT_LABELS.get(result.get('research_variant'), '当前规则')} · 单边 {result['assumptions']['one_way_cost_bps']:g} bp"
        pieces.append(f"<details><summary>{h(title)}</summary>")
        performance = result.get("performance_period") or build_performance_period(result)
        pieces.append("<h3>逐月权益与收益</h3>" + table(["月份", "覆盖", "月初权益", "月末权益", "月收益", "月末现金", "月末持股", "计价截止"],
            [[item["month"], {"boundary_covered": "月份首末覆盖", "partial": "部分月份", "unavailable": "无数据"}[item["coverage_status"]],
              number(item.get("begin_equity")), number(item.get("end_equity")),
              number(item["return_pct"]) + "%" if item["return_pct"] is not None else "—",
              number(item.get("cash")), item.get("quantity"), item.get("last_observation")]
             for item in performance["monthly_returns"]]))
        pieces.append("<p><small>权益包含现金与持仓市值，并已扣成交成本。部分月份只表示实际可用部分的收益；无数据不是零收益。跨缺失月份的权益变化不冒充一个月收益。</small></p>")
        if performance.get("yearly_summary"):
            pieces.append("<h3>连续账户的年度区间</h3>" + table(["开始月份", "结束月份", "覆盖", "年度收益"],
                [[item["start_month"], item["end_month"], "12个月首末覆盖" if item["full_year_covered"] else "历史不足，不能报全年",
                  number(item["return_pct"]) + "%" if item["return_pct"] is not None else "—"]
                 for item in performance["yearly_summary"]]))
        if not include_execution_details:
            pieces.append("</details>")
            continue
        pieces.append("<h3>规则参数</h3>" + table(["参数", "值"], list(result["assumptions"].items())))
        pieces.append("<h3>退出与撤单诊断</h3>" + table(["类型", "原因", "次数"],
            [["已平仓退出", label(reason), count] for reason, count in performance["diagnostics"]["closed_exit_reasons"].items()] +
            [["撤单", label(reason), count] for reason, count in performance["diagnostics"]["cancelled_reasons"].items()]))
        curve = result["equity_curve"]
        if len(curve) > 1:
            values = [point[key] for point in curve for key in ("equity", "benchmark_equity")]
            bottom, top = min(values), max(values)
            def line(key):
                return " ".join(f"{20 + i / (len(curve) - 1) * 960:.2f},{190 - (point[key] - bottom) / max(top - bottom, 1) * 160:.2f}" for i, point in enumerate(curve))
            pieces.append(f"<p><small>蓝：策略；灰：同股数一次买持。{h(curve[0]['date'])} 至 {h(curve[-1]['date'])}；纵轴 {number(bottom)} 至 {number(top)}。</small></p><svg viewBox='0 0 1000 220' role='img' aria-label='策略与基准净值'><polyline fill='none' stroke='#9ba8b9' stroke-width='2' points='{line('benchmark_equity')}'/><polyline fill='none' stroke='#1a64cb' stroke-width='2.5' points='{line('equity')}'/></svg>")
        pieces.append("<h3>确认信号</h3>" + table(["确认日", "方向 / 类型", "信号编号", "关联委托", "处理", "结构依据"],
            [[item.get("confirmed_date"), label(item.get("kind") or item.get("signal")), item.get("signal_id"), item.get("order_id"),
              label(item.get("disposition")), json.dumps(item.get("evidence") or item.get("context") or {}, ensure_ascii=False)] for item in result["signals"]]))
        pieces.append("<h3>全部委托及未成交原因</h3>" + table(["委托编号", "信号编号", "确认所在 K", "方向", "股数", "固定限价", "状态", "成交所在 K 标签", "成交阶段", "成交价", "当前等待原因"],
            [[item["id"], item["signal_id"], item["created_date"], label(item["action"]), item["quantity"], number(item["limit_price"], 3),
              label(item["status"]), item.get("fill_date"), label(item.get("fill_phase")), number(item.get("fill_price"), 3), label(item.get("wait_reason"))] for item in result["orders"]]))
        pieces.append("<h3>逐日执行事件</h3>" + table(["日期", "阶段", "委托编号", "信号编号", "数量", "价格", "原因"],
            [[item["date"], label(item["action"]), item.get("order_id"), item.get("signal_id"), item.get("quantity"),
              number(item.get("price"), 3), label(item.get("reason"))] for item in result["events"]]))
        pieces.append("<h3>已平仓批次</h3>" + table(["买入日", "卖出日", "股数", "买入价", "卖出价", "扣成本盈亏", "退出原因"],
            [[item["entry_date"], item["exit_date"], item["quantity"], number(item["entry_price"], 3), number(item["exit_price"], 3), number(item["pnl"]), label(item["exit_reason"])] for item in result["trades"]]))
        pieces.append("<h3>期末持仓批次</h3>" + table(["买入日", "买入委托", "股数", "买入价", "末日收盘", "未实现盈亏", "该批局部保护位"],
            [[item["entry_date"], item["id"], item["quantity"], number(item["entry_price"], 3), number(item["last_close"], 3), number(item["unrealized_pnl"]), number(item["stop_price"], 3)] for item in result["open_lots"]]))
        pieces.append("<h3>逐 K 结构状态</h3>" + table(["状态", "K 数"],
            [(label(state), days) for state, days in result["analysis_status_counts"].items()]) + "</details>")
    pieces.append("<h2>解释边界</h2><div class='card'>自选样本存在事后选样偏差；短历史和少量成交不能证明策略有效。未完整重建历史 ST、IPO 涨跌停、封单排队、市场冲击、停牌期限、汇率及逐时点公司行动。前复权价格依赖当前调整因子。日 K 路径假设可能影响同日多单和止损结果，研究回测不等同实时报价模拟成交。</div></main></html>")
    destination.write_text("\n".join(pieces), encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", type=Path, default=PROJECT / "build" / "backtest-data")
    parser.add_argument("--output", type=Path, default=PROJECT / "build" / "backtest-results")
    parser.add_argument("--start", default="2024-10-01")
    parser.add_argument("--end", help="Inclusive final date; later bars are excluded before analysis")
    parser.add_argument("--initial-cash", type=float, default=500000)
    parser.add_argument("--interval", choices=list(INTERVAL_LABELS), default="1d")
    parser.add_argument("--execution-interval", choices=["same","5m"], default="same",
                        help="same preserves old CLI input cadence; 5m requires explicit raw 5m input and derives selected minute signals. GUI minute research always executes on 5m.")
    parser.add_argument("--model", choices=list(MODEL_LABELS), default="stroke_proxy",
                        help="Opt-in completed-movement recursive research subset; default keeps existing stroke proxy")
    parser.add_argument("--completion-policy", choices=list(COMPLETION_LABELS), default="first_completed_return",
                        help="Recursive partition: revised first completed return, or preserve_trend to reproduce the old research model")
    parser.add_argument("--symbols", nargs="+", default=DEFAULT_SYMBOLS)
    parser.add_argument("--costs", nargs="+", type=float, default=[15, 30])
    parser.add_argument("--modes", nargs="+", choices=list(MODE_LABELS), default=list(MODE_LABELS))
    parser.add_argument("--order-quantity", type=int, help="Every buy uses these exact shares; omitted means one symbol-specific minimum lot")
    parser.add_argument("--confirmation", choices=["legacy", "retest"], default="legacy")
    parser.add_argument("--entry-policy", choices=["legacy", "validated"], default="legacy")
    parser.add_argument("--buy-order-ttl-bars", type=int, help="Positive-volume executable bars; omitted means no buy expiry")
    parser.add_argument("--exit-reprice-bars", type=int, help="Input bars between repricing ordinary exits; omitted keeps the limit")
    parser.add_argument("--corporate-actions", type=Path, help="Verified action manifest with actions keyed by symbol; raw execution data only")
    args = parser.parse_args()
    if args.execution_interval=="5m" and args.interval=="1d":
        parser.error("5m execution requires --interval 5m, 30m or 60m; daily CLI remains same cadence")
    execution_interval = args.interval if args.execution_interval=="same" else "5m"
    ledger_confirmation = "retest" if args.model=="recursive_completed_subset" else args.confirmation
    actual_confirmation = "completed_lower_type" if args.model=="recursive_completed_subset" else args.confirmation
    from chan_strategy import analyze_chan
    from chan_research import build_chan_research
    from corporate_actions import prepare_prices
    from corporate_action_catalog import NAMES, actions_for_data
    action_input = json.loads(args.corporate_actions.read_text(encoding="utf-8"))["actions"] if args.corporate_actions else {}
    args.output.mkdir(parents=True, exist_ok=True)
    manifest = json.loads((args.data / "manifest.json").read_text(encoding="utf-8"))
    manifest["settings"] = {"start": args.start, "end": args.end, "initial_cash": args.initial_cash,
                            "costs_bps": args.costs, "modes": args.modes, "interval": args.interval,
                            "confirmation": actual_confirmation, "requested_proxy_confirmation":args.confirmation,
                            "ledger_confirmation":ledger_confirmation,"model":args.model,
                            "completion_policy":args.completion_policy,
                            "execution_interval":execution_interval,"execution_interval_request":args.execution_interval,
                            "entry_policy": args.entry_policy,
                            "buy_order_ttl_bars": args.buy_order_ttl_bars, "exit_reprice_bars": args.exit_reprice_bars}
    results = []
    for code in args.symbols:
        payload = json.loads((args.data / f"{code}.json").read_text(encoding="utf-8"))
        used_bars = [row for row in payload["klines"] if not args.end or row["date"][:10] <= args.end]
        input_file = args.output / f"{code}-bars.json"
        input_file.write_text(json.dumps(used_bars, ensure_ascii=False, indent=2), encoding="utf-8")
        metadata = dict(payload["metadata"])
        if args.execution_interval=="5m":
            declared = metadata.get("interval")
            row_intervals = {row.get("interval") for row in used_bars if row.get("interval") is not None}
            if (declared not in (None,"5m") or any(value!="5m" for value in row_intervals)
                    or not (declared=="5m" or used_bars and all(row.get("interval")=="5m" for row in used_bars))):
                raise ValueError(f"{code}: --execution-interval 5m requires metadata.interval=5m or every row.interval=5m; old30/60 bars cannot be relabelled")
            if metadata.get("adjustment") not in ("none","raw","unadjusted"):
                raise ValueError(f"{code}: unified5m execution requires explicitly raw unadjusted data, not qfq/unknown")
        metadata.update(cached_last_date=metadata.get("last_date"), bars=len(used_bars),
                        first_date=used_bars[0]["date"] if used_bars else None,
                        last_date=used_bars[-1]["date"] if used_bars else None,
                        input_file=input_file.name, input_sha256=sha256(input_file.read_bytes()).hexdigest())
        manifest["symbols"][code] = metadata
        actions, warnings = actions_for_data(code, metadata.get("adjustment", "unspecified"),
            metadata.get("last_date"), explicit=action_input.get(code))
        signal_bars, prepared_actions = prepare_prices(used_bars, actions) if actions else (used_bars, [])
        if args.execution_interval=="5m":
            from minute_signal_worker import aggregate_signal_bars
            signal_bars=aggregate_signal_bars(signal_bars,code,args.interval)
            if not signal_bars:
                raise ValueError(f"{code}: no complete signal-period groups in raw5m input")
        metadata.update(code=code,name=NAMES.get(code, metadata.get("name", code)), corporate_actions=prepared_actions,
                        corporate_action_warnings=warnings,signal_interval=args.interval,
                        execution_interval=execution_interval,signal_bars=len(signal_bars))
        for mode in args.modes:
            diagnostics = build_chan_research(signal_bars, mode=mode, start=args.start, end=args.end, interval=args.interval,
                                             confirmation=ledger_confirmation,model=args.model,completion_policy=args.completion_policy)
            cache = {}
            def cached_signal(prefix, mode=mode):
                key = (len(prefix), mode)
                if key not in cache:
                    response = analyze_chan(prefix, mode=mode, confirmation=ledger_confirmation)
                    cache[key] = {"status": response.get("status"), "signals": response.get("signals", [])}
                return cache[key]
            fixed_analysis=None
            if args.execution_interval=="5m" or args.model=="recursive_completed_subset":
                if args.model=="recursive_completed_subset":
                    from chan_recursive import analyze_recursive_chan
                    fixed_analysis=analyze_recursive_chan(signal_bars,mode=mode,precision=args.interval,
                                                          completion_policy=args.completion_policy)
                else:
                    fixed_analysis=analyze_chan(signal_bars,mode=mode,confirmation=ledger_confirmation)
                cached_signal=native_journal_signal_fn(fixed_analysis,signal_bars)
            for cost in args.costs:
                print(f"Running {symbol_label(metadata)} {args.model} {args.interval}/{execution_interval} {mode} {cost:g}bp", flush=True)
                result = run_backtest(used_bars, code, mode=mode, start=args.start, end=args.end,
                                      initial_cash=args.initial_cash, cost_bps=cost, interval=execution_interval,
                                      signal_fn=cached_signal, order_quantity=args.order_quantity,
                                      confirmation=ledger_confirmation, entry_policy=args.entry_policy,
                                      buy_order_ttl_bars=args.buy_order_ttl_bars, exit_reprice_bars=args.exit_reprice_bars,
                                      corporate_actions=actions)
                result["data_metadata"] = metadata
                result["name"] = metadata["name"]
                result.update(model=args.model,signal_interval=args.interval,execution_interval=execution_interval)
                result["assumptions"].update(model=args.model,confirmation=actual_confirmation,
                    ledger_confirmation=ledger_confirmation,signal_interval=args.interval,execution_interval=execution_interval,
                    model_scope=(fixed_analysis or {}).get("scope","Strict stroke/three-stroke center proxy, not completed recursive movements"),
                    signal_execution="next raw execution bar after the completed signal bar; no higher-bar future events exposed")
                if args.model == "recursive_completed_subset":
                    result["assumptions"].update(completion_policy=args.completion_policy,
                                                  actual_model=(fixed_analysis or {}).get("model"))
                result["strategy_diagnostics"] = diagnostics
                attach_performance_period(result, metadata)
                results.append(result)
                (args.output / f"{code}-{mode}-{cost:g}bp.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
                print(f"  signals={result['counters']['buy_signals']} entries={result['counters']['entries']} active={result['counters']['active_orders']} return={result['metrics']['return_pct']:.2f}%", flush=True)
    summaries = [{key: value for key, value in result.items() if key not in ("equity_curve", "trades", "signals", "orders", "events", "data_metadata")} for result in results]
    manifest["status"] = "completed"
    (args.output / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    (args.output / "summary.json").write_text(json.dumps(summaries, ensure_ascii=False, indent=2), encoding="utf-8")
    render_report(manifest, results, args.output / "策略回测报告.html", args.start)
    print(f"Report: {args.output / '策略回测报告.html'}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
