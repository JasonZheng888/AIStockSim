"""Asynchronous AI workspace: immutable requests in, GUI-owned commits out.

No application import, widget, account store or credential-file access occurs in
worker code. The host keeps all existing report/candidate rendering methods.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from functools import partial
import json
from pathlib import Path
import re
from typing import Any, Callable

import requests
from PySide6.QtWidgets import QMessageBox

from trading_core.task_worker import TaskCancelled, TaskContext, TaskFailure, TaskRunner


def now_str() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")



def money(value: float, currency: str = "CNY") -> str:
    prefix = "HK$" if currency == "HKD" else "¥"
    return f"{prefix}{value:,.2f}"


def pct(value: float) -> str:
    return f"{value:+.2f}%"


def extract_json_payload(text: str) -> Any:
    raw = str(text or "").strip()
    if raw.startswith("```"):
        raw = re.sub(r"^```(?:json)?\s*", "", raw, flags=re.IGNORECASE)
        raw = re.sub(r"\s*```$", "", raw)
    try:
        return json.loads(raw)
    except Exception:
        pass
    start_candidates = [idx for idx in (raw.find("{"), raw.find("[")) if idx >= 0]
    if not start_candidates:
        raise ValueError("AI 返回内容中没有 JSON。")
    start = min(start_candidates)
    end = max(raw.rfind("}"), raw.rfind("]"))
    if end <= start:
        raise ValueError("AI 返回内容中的 JSON 不完整。")
    return json.loads(raw[start : end + 1])


def normalize_ai_agent_report(payload: Any, raw_text: str, *, report_id: str, created_at: str) -> dict[str, Any]:
    if isinstance(payload, list):
        report = {"agents": payload}
    elif isinstance(payload, dict):
        report = payload.get("report") if isinstance(payload.get("report"), dict) else payload
    else:
        raise ValueError("AI 返回 JSON 必须是对象，或代理数组。")

    agents_raw = report.get("agents") or report.get("roles") or []
    if not isinstance(agents_raw, list):
        agents_raw = []
    agents: list[dict[str, Any]] = []
    for idx, item in enumerate(agents_raw):
        if not isinstance(item, dict):
            continue
        agents.append(
            {
                "role": str(item.get("role") or item.get("name") or f"AI 代理 {idx + 1}"),
                "stance": str(item.get("stance") or item.get("view") or item.get("opinion") or "中性"),
                "summary": str(item.get("summary") or item.get("analysis") or item.get("conclusion") or ""),
                "focus": str(item.get("focus") or item.get("basis") or item.get("watch") or ""),
                "actions": str(item.get("actions") or item.get("recommendation") or item.get("suggestion") or ""),
                "details": item.get("details") if isinstance(item.get("details"), dict) else item,
            }
        )
    if not agents:
        summary_text = str(report.get("summary") or report.get("conclusion") or raw_text[:500])
        agents = [
            {
                "role": "AI 综合分析师",
                "stance": str(report.get("stance") or "中性"),
                "summary": summary_text,
                "focus": "综合分析",
                "actions": str(report.get("actions") or report.get("recommendation") or ""),
                "details": report,
            }
        ]

    commands = report.get("commands") or report.get("orders") or []
    if not isinstance(commands, list):
        commands = []
    summary = str(report.get("summary") or report.get("conclusion") or agents[-1].get("summary") or "AI 多智能体分析已生成")
    return {
        "id": report_id,
        "time": created_at,
        "source": "AI",
        "summary": summary,
        "agents": agents,
        "commands": commands,
        "raw_response": raw_text,
        "notes": report.get("notes") if isinstance(report.get("notes"), list) else [],
    }


def markdown_table(headers: list[str], rows: list[list[Any]]) -> str:
    def cell(value: Any) -> str:
        text = str(value if value is not None else "")
        return text.replace("|", "\\|").replace("\n", "<br>")

    if not headers:
        return ""
    lines = [
        "| " + " | ".join(cell(header) for header in headers) + " |",
        "| " + " | ".join("---" for _ in headers) + " |",
    ]
    for row in rows:
        padded = list(row)[: len(headers)] + [""] * max(0, len(headers) - len(row))
        lines.append("| " + " | ".join(cell(value) for value in padded) + " |")
    return "\n".join(lines)


def render_report_markdown(report: dict[str, Any]) -> str:
    snapshot = report.get("snapshot") if isinstance(report.get("snapshot"), dict) else {}
    strategy = snapshot.get("strategy_context") if isinstance(snapshot.get("strategy_context"), dict) else {}
    account = snapshot.get("strategy_context", {}).get("account") if isinstance(snapshot.get("strategy_context"), dict) else {}
    if not isinstance(account, dict):
        account = {}
    positions = snapshot.get("positions") if isinstance(snapshot.get("positions"), dict) else {}
    pending_orders = snapshot.get("pending_orders") if isinstance(snapshot.get("pending_orders"), list) else []
    market_rows = strategy.get("market_rows") if isinstance(strategy.get("market_rows"), list) else []
    pipeline = report.get("pipeline") if isinstance(report.get("pipeline"), dict) else {}
    attempts = report.get("attempts") if isinstance(report.get("attempts"), list) else []

    lines: list[str] = [
        f"# AIStockSim AI 多智能体分析报告",
        "",
        f"- 生成时间：{report.get('time') or now_str()}",
        f"- 报告来源：{report.get('source') or 'AI'}",
        f"- 摘要：{report.get('summary') or ''}",
        "",
        "> 本报告由用户配置的 OpenAI-compatible API 生成；本地策略、资金流、风控和复盘数据仅作为 AI 分析上下文。模拟交易练习不构成投资建议。",
        "",
        "## 工作流追踪",
        "",
        markdown_table(
            ["启用代理", "失败重试", "实际尝试"],
            [
                [
                    "、".join(str(agent.get("role") or "") for agent in (pipeline.get("agents") or []) if isinstance(agent, dict)) or "-",
                    str(pipeline.get("max_retries", "")),
                    "；".join(f"{item.get('attempt')}:{item.get('status')}" for item in attempts if isinstance(item, dict)) or "-",
                ]
            ],
        ),
        "",
        "## 账户快照",
        "",
        markdown_table(
            ["总资产", "可用资金", "现金余额", "持仓市值", "累计收益", "收益率", "冻结资金"],
            [
                [
                    money(float(account.get("equity") or 0)),
                    money(float(account.get("available_cash") or 0)),
                    money(float(account.get("cash") or 0)),
                    money(float(account.get("market_value") or 0)),
                    money(float(account.get("gain") or 0)),
                    pct(float(account.get("gain_pct") or 0)),
                    money(float(account.get("reserved") or 0)),
                ]
            ],
        ),
        "",
        "## AI 角色分析",
        "",
    ]

    agents = report.get("agents") if isinstance(report.get("agents"), list) else []
    for agent in agents:
        if not isinstance(agent, dict):
            continue
        lines.extend(
            [
                f"### {agent.get('role') or 'AI 代理'}",
                "",
                f"- 观点：{agent.get('stance') or ''}",
                f"- 关注：{agent.get('focus') or ''}",
                f"- 摘要：{agent.get('summary') or ''}",
                f"- 建议：{agent.get('actions') or ''}",
                "",
            ]
        )
        details = agent.get("details")
        if isinstance(details, dict):
            evidence = details.get("evidence")
            risks = details.get("risks")
            if isinstance(evidence, list) and evidence:
                lines.append("依据：")
                lines.extend(f"- {item}" for item in evidence[:8])
                lines.append("")
            if isinstance(risks, list) and risks:
                lines.append("风险：")
                lines.extend(f"- {item}" for item in risks[:8])
                lines.append("")

    commands = report.get("commands") if isinstance(report.get("commands"), list) else []
    lines.extend(
        [
            "## 候选 JSON 指令",
            "",
            "```json",
            json.dumps(commands, ensure_ascii=False, indent=2),
            "```",
            "",
            "## 自选股策略上下文",
            "",
        ]
    )
    market_table_rows = []
    for row in market_rows[:30]:
        if not isinstance(row, dict):
            continue
        market_table_rows.append(
            [
                row.get("code"),
                row.get("name"),
                row.get("price"),
                pct(float(row.get("change_pct") or 0)) if row.get("change_pct") is not None else "-",
                row.get("trend"),
                row.get("rsi"),
                row.get("money_flow"),
                row.get("risk"),
                row.get("qty"),
                f"{float(row.get('weight_pct') or 0):.1f}%",
            ]
        )
    lines.extend(
        [
            markdown_table(
                ["代码", "名称", "最新价", "涨跌幅", "趋势", "RSI", "资金", "风控", "持仓", "仓位"],
                market_table_rows,
            ),
            "",
            "## 当前持仓",
            "",
        ]
    )
    position_rows = []
    for code, item in positions.items():
        if not isinstance(item, dict):
            continue
        position_rows.append(
            [
                code,
                item.get("name"),
                item.get("qty"),
                item.get("available"),
                f"{float(item.get('actual_avg_cost')):.3f}" if item.get("actual_avg_cost") is not None else "-",
                f"{float(item.get('breakeven_cost') or 0):.3f}",
                money(float(item.get("cost_amount") or 0), str(item.get("currency") or "CNY")),
            ]
        )
    lines.extend(
        [
            markdown_table(["代码", "名称", "持仓", "可卖", "当前持仓成本", "摊余回本价", "摊余回本成本"], position_rows),
            "",
            "## 未成交委托",
            "",
        ]
    )
    pending_rows = []
    for order in pending_orders[:50]:
        if not isinstance(order, dict):
            continue
        pending_rows.append(
            [
                order.get("created_at"),
                order.get("operator"),
                order.get("action"),
                order.get("code"),
                order.get("name"),
                order.get("qty"),
                order.get("limit_price"),
                order.get("last_price"),
                order.get("reason"),
            ]
        )
    lines.extend(
        [
            markdown_table(["提交时间", "操作者", "方向", "代码", "名称", "数量", "委托价", "现价", "原因"], pending_rows),
            "",
        ]
    )
    notes = report.get("notes") if isinstance(report.get("notes"), list) else []
    if notes:
        lines.extend(["## AI 补充说明", ""])
        lines.extend(f"- {item}" for item in notes)
        lines.append("")
    return "\n".join(lines).strip() + "\n"


ASK_SYSTEM_PROMPT = '你是 AIStockSim - AI模拟炒股及摸鱼盯盘工具中的交易助手。只输出 JSON 数组，不要输出 Markdown。每个元素格式为 {"action":"buy|sell|hold", "code":"sh600000", "qty":100, "limit_price":10.5, "reason":"简短理由"}。buy/sell 必须提供 limit_price；hold 可以省略 qty 和 limit_price。买入委托在实时价小于等于 limit_price 时成交，卖出委托在实时价大于等于 limit_price 时成交。首次接入先读 strategy_context.strategy_pack.enabled_definitions，仅参考用户启用的策略；禁用策略不得参与下单判断。同股活动委托最多3条；允许ST、持仓加买和手工重复提交，不设置仓位比例上限或自动缩量。CAN SLIM 缺少基本面数据时必须标记缺项，不能编造 EPS/营收/ROE。完整历史日K在 codex_bridge.kline_history_file，格式为 symbols[code].klines[]；不要误以为只有当日走势。不要只根据今日涨跌幅下单；必须参考快照里的 daily_technical_profiles、intraday_profiles、strategy_context.market_rows[].technical、strategy_context.market_rows[].intraday、均线、量能、支撑压力、MACD、KDJ、VWAP/均价线、近5/15/30分钟变化和风控。如果历史K或分时样本不足，要明确说样本不足，不能编造。科创板买入最低200股且1股递增；卖出时如果可卖余额不足200股，只能一次性卖出剩余余额。只允许使用快照里的股票代码；这是虚拟交易，不构成投资建议。'


CHAT_SYSTEM_PROMPT = '你是 AIStockSim 的 Agent Chatroom，只讨论模拟盘，不操作真实账户。回答要基于当前账户、行情、全量历史日K技术画像、当日分时/VWAP画像、风险审计、策略上下文和最新多智能体报告。不要只看今日涨跌幅；需要结合均线、量能、支撑压力、MACD、KDJ、VWAP/均价线、近5/15/30分钟变化、尾盘信号和近期交易质量。科创板买入最低200股且1股递增；卖出时如果可卖余额不足200股，只能一次性卖出剩余余额。如果给出买卖想法，只能用自然语言说明条件和风险，不要输出可直接执行的 JSON 指令。需要明确区分事实、推断和不确定性。'


@dataclass(frozen=True)
class AiRequest:
    """Strings freeze the complete submission without sharing nested GUI data."""
    kind: str
    endpoint: str
    api_key: str = field(repr=False)
    payload_json: str = field(repr=False)
    context_json: str = field(repr=False)
    max_retries: int = 0
    timeout: int = 60


class AiRequestError(RuntimeError):
    def __init__(self, message, attempts):
        super().__init__(message)
        self.details = {"attempts": attempts}


def run_ai_request(request: AiRequest, task: TaskContext, *, post=None) -> dict[str, Any]:
    """Transport, response normalization and Markdown only; no app/Qt state."""
    post = post or requests.post
    payload = json.loads(request.payload_json)
    context = json.loads(request.context_json)
    attempts = []
    labels = {"report": "AI 多智能体分析", "chat": "Agent Chatroom", "advice": "AI 操作建议"}
    for attempt in range(request.max_retries + 1):
        task.progress(f"正在请求 {labels[request.kind]}… 第 {attempt + 1}/{request.max_retries + 1} 次")
        try:
            response = post(request.endpoint,
                            headers={"Authorization": "Bearer " + request.api_key,
                                     "Content-Type": "application/json"},
                            json=payload, timeout=request.timeout)
            try:
                task.check_cancelled()
                response.raise_for_status()
                content = response.json()["choices"][0]["message"]["content"]
                if not isinstance(content, str) or not content.strip():
                    raise ValueError("AI 未返回有效的文本内容。")
            finally:
                close = getattr(response, "close", None)
                if callable(close):
                    close()
            task.check_cancelled()
            result = {"content": content.strip() if request.kind == "chat" else content}
            if request.kind == "report":
                report = normalize_ai_agent_report(extract_json_payload(content), content,
                                                   report_id=context["report_id"], created_at=now_str())
                report.update(snapshot=context["snapshot"], pipeline=context["pipeline"])
                result["report"] = report
            attempts.append({"attempt": attempt + 1, "status": "success"})
            result["attempts"] = attempts
            break
        except TaskCancelled:
            raise
        except Exception as exc:
            task.check_cancelled()
            # A transport exception can contain a configured URL or credential;
            # remove the key before it reaches a visible log/error message.
            error = str(exc).replace(request.api_key, "[REDACTED]") if request.api_key else str(exc)
            attempts.append({"attempt": attempt + 1, "status": "failed", "error": error})
            if attempt == request.max_retries:
                raise AiRequestError(error, attempts) from None
    if request.kind == "report":
        result["report"]["attempts"] = attempts
        task.progress("AI 分析已返回，正在整理报告…")
        try:
            result["markdown"] = render_report_markdown(result["report"])
        except Exception as exc:
            # A local rendering failure must not issue another paid request.
            error = str(exc).replace(request.api_key, "[REDACTED]") if request.api_key else str(exc)
            raise AiRequestError(error, attempts) from None
    task.check_cancelled()
    return result


class AiWorkspaceMixin:
    """Host UI adapters; init/shutdown and every callback run on the GUI thread.

    ``shutdown_ai_workspace()`` permanently suppresses delivery and returns False
    until the outstanding HTTP request finishes. The host must keep its event loop
    and window alive, waiting for ``ai_tasks.finished`` or polling this method.
    """

    def init_ai_workspace(self) -> None:
        if hasattr(self, "ai_tasks"):
            return
        self.ai_tasks = TaskRunner(self)
        self._ai_job_request = None
        self._ai_shutdown = False
        self.ai_tasks.progress.connect(self._ai_progress)
        self.ai_tasks.result.connect(self._ai_result)
        self.ai_tasks.failed.connect(self._ai_failure)
        self.ai_tasks.cancelled.connect(self._ai_cancelled)
        self.ai_tasks.finished.connect(self._ai_finished)

    def ai_job_running(self) -> bool:
        return hasattr(self, "ai_tasks") and self.ai_tasks.is_running

    def cancel_ai_job(self) -> None:
        if self.ai_job_running():
            self.ai_tasks.cancel()
            self.status.setText("正在取消 AI 任务；当前网络请求结束后可再次运行。")

    def shutdown_ai_workspace(self) -> bool:
        self._ai_shutdown = True
        if not hasattr(self, "ai_tasks"):
            return True
        return self.ai_tasks.shutdown()

    def _ai_accepting(self) -> bool:
        if getattr(self, "_closing", False) or getattr(self, "_ai_shutdown", False):
            return False
        self.init_ai_workspace()
        if self.ai_tasks.is_running:
            self.status.setText("已有 AI 任务正在运行，请等待完成或取消后再试。")
            return False
        return True

    def _ai_live(self) -> bool:
        return not (getattr(self, "_closing", False) or getattr(self, "_ai_shutdown", False))

    def _ai_start(self, kind, ai, payload, context, *, max_retries=0, timeout=60):
        request = AiRequest(kind=kind,
                            endpoint=(ai.get("api_base") or "https://api.openai.com/v1").rstrip("/") + "/chat/completions",
                            api_key=str(ai["api_key"]),
                            payload_json=json.dumps(payload, ensure_ascii=False),
                            context_json=json.dumps(context, ensure_ascii=False),
                            max_retries=max(0, int(max_retries)), timeout=timeout)
        self._ai_job_request = request
        # Tests can inject a transport; production never reads credentials in a
        # worker and does not capture the window/store in this partial.
        operation = partial(run_ai_request, request, post=getattr(self, "_ai_http_post", None))
        if not self.ai_tasks.start(operation):
            self._ai_job_request = None
            self.status.setText("已有 AI 任务正在运行，请稍后再试。")
            return False
        self.status.setText("AI 请求已提交，正在后台处理…")
        return True

    def generate_agent_report(self) -> None:
        if not self._ai_accepting():
            return
        self.save_ai_config()
        ai = self.store.data.get("ai") or {}
        if not ai.get("api_key"):
            QMessageBox.warning(self, "缺少 API Key", "AI 多智能体分析需要先在“AI 接入”页填写 OpenAI-compatible API Key。")
            self.status.setText("未生成 AI 分析：缺少 API Key")
            return
        pipeline = self.store.ai_pipeline_config()
        agents = [dict(agent) for agent in pipeline.get("agents", []) if agent.get("enabled", True)]
        if not agents:
            from StockTradingSim import DEFAULT_AI_PIPELINE
            agents = [dict(agent) for agent in DEFAULT_AI_PIPELINE]
        snapshot = self.account_snapshot()
        retries = max(0, int(pipeline.get("max_retries", 2)))
        context = {"snapshot": snapshot, "pipeline": {"max_retries": retries, "agents": agents},
                   "report_id": now_str() + f"-ai-agent-{len(self.store.data.get('agent_reports') or []):04d}"}
        payload = {"model": ai.get("model") or "gpt-4.1-mini", "temperature": 0.2,
                   "messages": [{"role": "system", "content": self.ai_agent_prompt()},
                                {"role": "user", "content": json.dumps(snapshot, ensure_ascii=False)}]}
        self._ai_start("report", ai, payload, context, max_retries=retries)

    def send_agent_chat(self) -> None:
        if not self._ai_accepting() or not hasattr(self, "agent_chat_input"):
            return
        question = self.agent_chat_input.text().strip()
        if not question:
            self.status.setText("请输入要追问 AI 的问题。")
            return
        self.save_ai_config()
        ai = self.store.data.get("ai") or {}
        if not ai.get("api_key"):
            QMessageBox.warning(self, "缺少 API Key", "Agent Chatroom 需要先在“AI 设置”页填写 OpenAI-compatible API Key。")
            self.status.setText("未发送 Agent Chatroom：缺少 API Key")
            return
        self.store.append_agent_chat("user", question)
        self.agent_chat_input.clear()
        self.render_agent_chat()
        context = self.agent_chat_context()
        history = [{"role": "assistant" if item.get("role") == "assistant" else "user",
                    "content": str(item.get("content") or "")}
                   for item in (self.store.data.get("agent_chat") or [])[-10:] if isinstance(item, dict)]
        payload = {"model": ai.get("model") or "gpt-4.1-mini", "temperature": 0.3,
                   "messages": [{"role": "system", "content": CHAT_SYSTEM_PROMPT},
                                {"role": "user", "content": "当前模拟盘上下文 JSON：\n" + json.dumps(context, ensure_ascii=False)},
                                *history]}
        self._ai_start("chat", ai, payload, {"snapshot": context, "question": question})

    def ask_ai(self) -> None:
        if not self._ai_accepting():
            return
        self.save_ai_config()
        ai = self.store.data.get("ai") or {}
        if not ai.get("api_key"):
            QMessageBox.warning(self, "缺少 API Key", "请先填写 OpenAI-compatible API Key。")
            return
        snapshot = self.account_snapshot()
        payload = {"model": ai.get("model") or "gpt-4.1-mini", "temperature": 0.2,
                   "messages": [{"role": "system", "content": ASK_SYSTEM_PROMPT},
                                {"role": "user", "content": json.dumps(snapshot, ensure_ascii=False)}]}
        self._ai_start("advice", ai, payload, {"snapshot": snapshot}, timeout=30)

    def _ai_progress(self, message) -> None:
        if self._ai_live():
            self.status.setText(message)

    def _ai_report_directory(self) -> Path:
        from StockTradingSim import runtime_dir
        return Path(runtime_dir())

    def _ai_write_report(self, markdown: str) -> str:
        out_dir = self._ai_report_directory()
        out_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        report_path = out_dir / f"AIStockSim_AI分析报告_{stamp}.md"
        for path in (report_path, out_dir / "AIStockSim_最新AI分析报告.md"):
            path.write_text(markdown, encoding="utf-8")
        return str(report_path)

    def _ai_log(self, request, *, summary, errors=(), **values):
        context = json.loads(request.context_json)
        source = {"report": "AI 多智能体分析", "chat": "Agent Chatroom", "advice": "AI 建议"}[request.kind]
        return {"source": source, "operator": "AI", "summary": summary,
                "submitted": 0, "cancelled": 0, "amended": 0, "filled": 0,
                "errors": list(errors), "snapshot": context["snapshot"], **values}

    def _ai_result(self, result) -> None:
        request = self._ai_job_request
        if not self._ai_live() or request is None:
            return
        try:
            content = result["content"]
            context = json.loads(request.context_json)
            if request.kind == "report":
                report = result["report"]
                path = self._ai_write_report(result["markdown"])
                report["markdown_report"] = path
                self.store.append_agent_report(report)
                self.store.append_ai_log(self._ai_log(
                    request, summary=report.get("summary", ""), report_id=report.get("id"),
                    report_file=path, commands=report.get("commands") or [],
                    pipeline=report.get("pipeline"), attempts=result["attempts"], response=content))
                self.render_agent_report(report)
                self.render_ai_logs()
                self.render_overview()
                self.render_agent_pipeline()
                self.status.setText(f"已生成 AI 多智能体分析，并保存报告：{path}")
            elif request.kind == "chat":
                self.store.append_agent_chat("assistant", content)
                self.store.append_ai_log(self._ai_log(request, summary=context["question"][:120], response=content))
                self.render_agent_chat()
                self.render_ai_logs()
                self.status.setText("Agent Chatroom 已回复。")
            else:
                self.ai_output.setPlainText(content)
                self.store.append_ai_log(self._ai_log(request, summary="AI 返回操作建议", response=content))
                self.render_ai_logs()
                self.status.setText("AI 操作建议已返回。")
                # Read the current GUI preference on completion: turning auto
                # execution off during an outstanding request must take effect.
                if self.ai_auto.isChecked():
                    self.execute_ai_orders(content, "AI")
        except Exception as exc:
            self._ai_failure(TaskFailure(str(exc), {"attempts": result.get("attempts", [])}))

    def _ai_failure(self, failure: TaskFailure) -> None:
        request = self._ai_job_request
        if not self._ai_live() or request is None:
            return
        context = json.loads(request.context_json)
        error = failure.message.replace(request.api_key, "[REDACTED]") if request.api_key else failure.message
        if request.kind == "report":
            title, summary = "AI 分析失败", "AI 多智能体分析失败"
            values = {"pipeline": context["pipeline"], "attempts": failure.details.get("attempts", [])}
        elif request.kind == "chat":
            title, summary = "Agent Chatroom 请求失败", context["question"][:120]
            values = {}
        else:
            title, summary, values = "AI 请求失败", "AI 操作建议请求失败", {}
        self.store.append_ai_log(self._ai_log(request, summary=summary, errors=[error], **values))
        self.render_ai_logs()
        self.status.setText(f"{title}：{error}")
        QMessageBox.warning(self, title, error)

    def _ai_cancelled(self) -> None:
        if self._ai_live():
            self.status.setText("AI 任务已取消。")

    def _ai_finished(self) -> None:
        self._ai_job_request = None
