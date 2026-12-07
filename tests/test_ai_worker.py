"""Offline AI lifecycle tests: no application config, HTTP, or trading account."""
import json
import os
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import QThread, QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QWidget

import ai_workspace
from ai_workspace import AiWorkspaceMixin
from trading_core.task_worker import TaskRunner


APP = QApplication.instance() or QApplication([])


def spin_until(predicate, timeout=3):
    deadline = time.monotonic() + timeout
    while not predicate() and time.monotonic() < deadline:
        QTest.qWait(5)
    if not predicate():
        raise AssertionError("Background operation did not finish in time")


class Response:
    def __init__(self, content):
        self.content = content
        self.closed = False

    def raise_for_status(self):
        pass

    def json(self):
        return {"choices": [{"message": {"content": self.content}}]}

    def close(self):
        self.closed = True


class Transport:
    def __init__(self, outcomes, *, blocked=False):
        self.outcomes = outcomes
        self.calls = []
        self.responses = []
        self.entered = threading.Event()
        self.release = threading.Event()
        if not blocked:
            self.release.set()

    def __call__(self, url, **kwargs):
        self.calls.append((url, kwargs, QThread.currentThread()))
        self.entered.set()
        if not self.release.wait(3):
            raise TimeoutError("fake transport timed out")
        outcome = self.outcomes[min(len(self.calls) - 1, len(self.outcomes) - 1)]
        if isinstance(outcome, Exception):
            raise outcome
        response = Response(outcome)
        self.responses.append(response)
        return response


class UiValue:
    def __init__(self, host, value=""):
        self.host, self.value = host, value

    def setText(self, value):
        self.host.assert_gui()
        self.value = value

    setPlainText = setText

    def text(self):
        self.host.assert_gui()
        return self.value

    def clear(self):
        self.setText("")

    def isChecked(self):
        self.host.assert_gui()
        return bool(self.value)


class MemoryStore:
    def __init__(self, host):
        self.host = host
        self.data = {"ai": {"api_key": "fake-only-secret", "api_base": "https://invalid.test/v1", "model": "fake"},
                     "agent_reports": [], "agent_chat": [], "ai_logs": []}

    def ai_pipeline_config(self):
        self.host.assert_gui()
        return {"max_retries": 2, "agents": [{"role": "技术分析师", "enabled": True}]}

    def append_agent_report(self, item):
        self.host.assert_gui()
        self.data["agent_reports"].append(item)

    def append_ai_log(self, item):
        self.host.assert_gui()
        self.data["ai_logs"].append(item)

    def append_agent_chat(self, role, content):
        self.host.assert_gui()
        self.data["agent_chat"].append({"role": role, "content": content})


class Host(QWidget, AiWorkspaceMixin):
    def __init__(self, directory, transport):
        super().__init__()
        self._closing = False
        self.directory = Path(directory)
        self.store = MemoryStore(self)
        self.snapshot = {"positions": {"sh600000": {"qty": 100}}, "strategy_context": {"account": {"cash": 10000}}}
        self.snapshot_calls = 0
        self.status, self.ai_output = UiValue(self), UiValue(self)
        self.agent_chat_input, self.ai_auto = UiValue(self), UiValue(self, False)
        self._ai_http_post = transport
        self.executions, self.rendered, self.saved = [], [], 0
        self.init_ai_workspace()

    def assert_gui(self):
        if QThread.currentThread() != APP.thread():
            raise AssertionError("Worker touched a UI/store method")

    def save_ai_config(self):
        self.assert_gui()
        self.saved += 1

    def account_snapshot(self):
        self.assert_gui()
        self.snapshot_calls += 1
        return self.snapshot

    def agent_chat_context(self):
        return self.account_snapshot()

    def ai_agent_prompt(self):
        self.assert_gui()
        return "offline report prompt"

    def _ai_report_directory(self):
        self.assert_gui()
        return self.directory

    def render_agent_report(self, report):
        self.assert_gui()
        self.rendered.append(report)

    def render_ai_logs(self):
        self.assert_gui()

    render_overview = render_ai_logs
    render_agent_pipeline = render_ai_logs
    render_agent_chat = render_ai_logs

    def execute_ai_orders(self, content, operator):
        self.assert_gui()
        self.executions.append((content, operator))


class AiWorkspaceTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.hosts = []
        self.warning = patch.object(ai_workspace.QMessageBox, "warning").start()

    def tearDown(self):
        for host in self.hosts:
            host.shutdown_ai_workspace()
            host._ai_http_post.release.set()
            spin_until(lambda: not host.ai_job_running())
            host.close()
            host.deleteLater()
        patch.stopall()
        self.directory.cleanup()

    def host(self, outcomes, *, blocked=False):
        host = Host(self.directory.name, Transport(outcomes, blocked=blocked))
        self.hosts.append(host)
        return host

    def test_advice_keeps_gui_responsive_and_logs_the_submitted_snapshot(self):
        content = '[{"action":"hold","code":"sh600000"}]'
        host = self.host([content], blocked=True)
        host.ai_auto.value = True
        ticks = []
        timer = QTimer()
        timer.timeout.connect(lambda: ticks.append(1))
        timer.start(5)
        host.ask_ai()
        spin_until(host._ai_http_post.entered.is_set)
        host.snapshot["positions"]["sh600000"]["qty"] = 900
        spin_until(lambda: len(ticks) >= 3)
        self.assertTrue(host.ai_job_running())
        self.assertFalse(host.store.data["ai_logs"])
        host._ai_http_post.release.set()
        spin_until(lambda: not host.ai_job_running())
        timer.stop()
        self.assertEqual(host.snapshot_calls, 1)
        self.assertEqual(host.ai_output.value, content)
        self.assertEqual(host.executions, [(content, "AI")])
        self.assertEqual(host.store.data["ai_logs"][0]["snapshot"]["positions"]["sh600000"]["qty"], 100)
        _, request, worker_thread = host._ai_http_post.calls[0]
        self.assertNotEqual(worker_thread, APP.thread())
        self.assertEqual(request["timeout"], 30)
        self.assertEqual(json.loads(request["json"]["messages"][1]["content"])["positions"]["sh600000"]["qty"], 100)
        self.assertTrue(all(response.closed for response in host._ai_http_post.responses))

    def test_busy_three_entry_points_do_not_append_duplicate_chat_or_save(self):
        host = self.host(["first response"], blocked=True)
        host.agent_chat_input.value = "first question"
        host.send_agent_chat()
        spin_until(host._ai_http_post.entered.is_set)
        host.agent_chat_input.value = "not yet submitted"
        host.send_agent_chat()
        host.generate_agent_report()
        host.ask_ai()
        self.assertEqual(host.saved, 1)
        self.assertEqual(len(host.store.data["agent_chat"]), 1)
        self.assertEqual(host.agent_chat_input.value, "not yet submitted")
        self.assertIn("已有 AI", host.status.value)
        host._ai_http_post.release.set()
        spin_until(lambda: not host.ai_job_running())
        self.assertEqual(len(host._ai_http_post.calls), 1)
        self.assertEqual(host.store.data["agent_chat"][-1], {"role": "assistant", "content": "first response"})

    def test_report_retries_invalid_json_and_computes_markdown_in_worker(self):
        content = json.dumps({"summary": "已核对数据", "agents": [{"name": "研究员", "analysis": "观察"}],
                              "orders": [{"action": "hold"}], "notes": ["仅模拟"]}, ensure_ascii=False)
        host = self.host([RuntimeError("first transient"), "not json", content])
        threads = []
        render = ai_workspace.render_report_markdown

        def render_checked(report):
            threads.append(QThread.currentThread())
            return render(report)

        with patch.object(ai_workspace, "render_report_markdown", render_checked):
            host.generate_agent_report()
            spin_until(lambda: not host.ai_job_running())
        self.assertEqual(len(host._ai_http_post.calls), 3)
        self.assertEqual(len(host.store.data["agent_reports"]), 1)
        report = host.store.data["agent_reports"][0]
        self.assertEqual([item["status"] for item in report["attempts"]], ["failed", "failed", "success"])
        self.assertEqual(report["agents"][0]["role"], "研究员")
        self.assertEqual(report["commands"], [{"action": "hold"}])
        self.assertEqual(report["raw_response"], content)
        self.assertEqual(report["pipeline"]["max_retries"], 2)
        self.assertIn("-ai-agent-0000", report["id"])
        self.assertIn("已核对数据", Path(report["markdown_report"]).read_text(encoding="utf-8"))
        self.assertEqual(len(threads), 1)
        self.assertNotEqual(threads[0], APP.thread())
        self.assertEqual(host.store.data["ai_logs"][0]["report_file"], report["markdown_report"])
        self.assertFalse(host.executions, "Report commands must remain reviewable candidates")
        self.assertIsNone(host._ai_job_request)

    def test_cancel_during_http_ignores_result_and_allows_later_request(self):
        host = self.host(['[{"action":"buy"}]'], blocked=True)
        host.ai_auto.value = True
        host.ask_ai()
        spin_until(host._ai_http_post.entered.is_set)
        host.cancel_ai_job()
        self.assertTrue(host.ai_job_running())
        host._ai_http_post.release.set()
        spin_until(lambda: not host.ai_job_running())
        self.assertFalse(host.executions)
        self.assertFalse(host.store.data["ai_logs"])
        self.assertEqual(host.ai_output.value, "")
        self.assertIn("已取消", host.status.value)
        self.assertTrue(all(response.closed for response in host._ai_http_post.responses))
        host.ai_auto.value = False
        host.ask_ai()
        spin_until(lambda: not host.ai_job_running())
        self.assertEqual(len(host.store.data["ai_logs"]), 1)

    def test_shutdown_during_retryable_failure_suppresses_retry_and_callbacks(self):
        host = self.host([RuntimeError("fake-only-secret timed out")], blocked=True)
        host.generate_agent_report()
        spin_until(host._ai_http_post.entered.is_set)
        self.assertFalse(host.shutdown_ai_workspace())
        status = host.status.value
        host._closing = True
        host._ai_http_post.release.set()
        spin_until(lambda: not host.ai_job_running())
        self.assertTrue(host.shutdown_ai_workspace())
        host.ask_ai()
        self.assertEqual(len(host._ai_http_post.calls), 1)
        self.assertFalse(host.store.data["agent_reports"])
        self.assertFalse(host.store.data["ai_logs"])
        self.assertFalse(list(Path(self.directory.name).iterdir()))
        self.assertEqual(host.status.value, status)
        self.warning.assert_not_called()

    def test_failure_preserves_attempt_trace_and_redacts_credential(self):
        host = self.host([RuntimeError("failure fake-only-secret")])
        host.generate_agent_report()
        spin_until(lambda: not host.ai_job_running())
        log = host.store.data["ai_logs"][0]
        self.assertEqual(len(log["attempts"]), 3)
        self.assertNotIn("fake-only-secret", json.dumps(log))
        self.assertIn("[REDACTED]", log["errors"][0])
        self.warning.assert_called_once()

    def test_render_failure_does_not_repeat_paid_http_request(self):
        host = self.host(['{"summary":"valid"}'])
        with patch.object(ai_workspace, "render_report_markdown", side_effect=ValueError("bad local data")):
            host.generate_agent_report()
            spin_until(lambda: not host.ai_job_running())
        self.assertEqual(len(host._ai_http_post.calls), 1)
        self.assertEqual(host.store.data["ai_logs"][0]["attempts"], [{"attempt": 1, "status": "success"}])
        self.assertFalse(host.store.data["agent_reports"])

    def test_disabling_auto_execution_while_request_pending_is_respected(self):
        host = self.host(['[{"action":"buy"}]'], blocked=True)
        host.ai_auto.value = True
        host.ask_ai()
        spin_until(host._ai_http_post.entered.is_set)
        host.ai_auto.value = False
        host._ai_http_post.release.set()
        spin_until(lambda: not host.ai_job_running())
        self.assertFalse(host.executions)
        self.assertEqual(len(host.store.data["ai_logs"]), 1)

    def test_empty_response_is_failure_not_chat_answer_or_auto_execution(self):
        host = self.host([None])
        host.agent_chat_input.value = "question"
        host.send_agent_chat()
        spin_until(lambda: not host.ai_job_running())
        self.assertEqual(len(host.store.data["agent_chat"]), 1)
        self.assertTrue(host.store.data["ai_logs"][0]["errors"])
        self.assertFalse(host.executions)

    def test_missing_key_starts_no_task_and_preserves_chat_input(self):
        host = self.host(["unused"])
        host.store.data["ai"]["api_key"] = ""
        host.agent_chat_input.value = "question"
        for method in (host.ask_ai, host.generate_agent_report, host.send_agent_chat):
            method()
            self.assertFalse(host.ai_job_running())
        self.assertEqual(host.agent_chat_input.value, "question")
        self.assertFalse(host.store.data["agent_chat"])
        self.assertFalse(host._ai_http_post.calls)


class TaskRunnerTests(unittest.TestCase):
    def test_completed_but_undelivered_result_is_still_single_job_and_cancellable(self):
        runner = TaskRunner()
        computed = threading.Event()
        received, finished = [], []
        runner.result.connect(received.append)
        runner.finished.connect(lambda: finished.append(QThread.currentThread()))

        def operation(context):
            computed.set()
            return "must be discarded"

        self.assertTrue(runner.start(operation))
        # Deliberately let the thread finish without pumping GUI delivery.
        self.assertTrue(computed.wait(2))
        self.assertFalse(runner.start(operation))
        runner.cancel()
        spin_until(lambda: not runner.is_running)
        self.assertFalse(received)
        self.assertEqual(finished, [APP.thread()])
        self.assertTrue(runner.shutdown())
        self.assertFalse(runner.start(operation))
        runner.deleteLater()


if __name__ == "__main__":
    unittest.main()
