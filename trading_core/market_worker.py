"""Single-worker Qt market coordinator; workers never touch widgets or accounts.

A provider is constructed and used only in its worker thread. Quotes are emitted
before watch/history work. History is interruptible between symbols, and a newer
request is coalesced instead of creating overlapping network jobs.
"""
from __future__ import annotations

from copy import deepcopy
import threading
import time
from typing import Callable

from PySide6.QtCore import QObject, QThread, Qt, Signal, Slot

from trading_core.watch_quotes import fetch_watch_rows


def _codes(values):
    return list(dict.fromkeys(str(code).strip().lower() for code in (values or []) if str(code).strip()))


def _result(request, phase, **values):
    return {"request_id": request["request_id"], "phase": phase,
            "codes": list(request["codes"]), "watch_request": deepcopy(request.get("watch_request")),
            "quotes": {}, "flows": {}, "bars": {}, "intraday": {},
            "watch_rows": [], "watch_sign": [], "errors": [], **values}


def _merge(previous, incoming):
    if previous is None:
        return deepcopy(incoming)
    merged = deepcopy(incoming)
    for key in ("codes", "daily_codes", "flow_codes", "intraday_codes"):
        merged[key] = _codes(previous[key] + incoming[key])
    merged["force"] = previous["force"] or incoming["force"]
    merged["include_history"] = previous["include_history"] or incoming["include_history"]
    if incoming.get("watch_request") is None:
        merged["watch_request"] = deepcopy(previous.get("watch_request"))
    return merged


class _MarketWorker(QObject):
    result = Signal(object)
    completed = Signal(int)

    def __init__(self, factory, watch_fetcher, stop_event, history_yield, batch_size, clock, bar_sink):
        super().__init__()
        self._factory = factory
        self._watch_fetcher = watch_fetcher
        self._stop_event = stop_event
        self._history_yield = history_yield
        self._batch_size = max(1, int(batch_size))
        self._clock = clock
        self._bar_sink = bar_sink
        self._provider = None
        self._success = {}
        self._attempt = {}
        self._cursor = {}

    def _stopping(self):
        return self._stop_event.is_set() or QThread.currentThread().isInterruptionRequested()

    @Slot()
    def stop(self):
        try:
            if self._provider is not None:
                session = getattr(self._provider, "session", None)
                if session is not None and callable(getattr(session, "close", None)):
                    session.close()
        finally:
            self._provider = None
            QThread.currentThread().quit()

    @Slot(object)
    def execute(self, request):
        try:
            if self._stopping():
                return
            if self._provider is None:
                self._provider = self._factory()
            try:
                quotes = self._provider.fetch(request["codes"])
                errors = [{"stage": "quotes", "code": code, "message": "未返回有效报价，保留旧缓存"}
                          for code in request["codes"] if code not in quotes]
                self.result.emit(_result(request, "quotes", quotes=quotes, errors=errors))
            except Exception as exc:
                self.result.emit(_result(request, "quotes", errors=[{"stage": "quotes", "message": str(exc)}]))
            if self._stopping():
                return
            watch = request.get("watch_request")
            if watch is not None:
                try:
                    codes = watch.get("codes", [])
                    rows, signs = ([], []) if not codes else self._watch_fetcher(
                        codes, short_code=bool(watch.get("short_code", False)),
                        name_length=max(0, int(watch.get("name_length", 0))),
                        b1s1_display=watch.get("b1s1_display", "qty"),
                        session=getattr(self._provider, "session", None))
                    self.result.emit(_result(request, "watch", watch_rows=rows, watch_sign=signs, watch_valid=True))
                except Exception as exc:
                    self.result.emit(_result(request, "watch", watch_valid=False,
                                             errors=[{"stage": "watch", "message": str(exc)}]))
            if request["include_history"] and not self._stopping():
                self._fetch_history(request)
        except Exception as exc:
            self.result.emit(_result(request, "error", errors=[{"stage": "worker", "message": f"{type(exc).__name__}: {exc}"}]))
        finally:
            self.completed.emit(request["request_id"])
            if self._stopping():
                self.stop()

    def _fetch_history(self, request):
        count = 0
        categories = (("daily", "daily_codes", "fetch_daily_klines", "bars", 1800),
                      ("flows", "flow_codes", "fetch_money_flows", "flows", 120),
                      ("intraday", "intraday_codes", "fetch_intraday_points", "intraday", 20))
        for kind, codes_key, method_name, output_key, ttl in categories:
            codes = request[codes_key]
            if not codes:
                continue
            start = self._cursor.get(kind, 0) % len(codes)
            handled = 0
            for offset in range(len(codes)):
                if self._stopping() or (count > 0 and self._history_yield.is_set()):
                    return
                index = (start + offset) % len(codes)
                code = codes[index]
                key, now = (kind, code), self._clock()
                if not request["force"]:
                    successful, attempted = self._success.get(key), self._attempt.get(key)
                    if successful is not None and now - successful < ttl:
                        continue
                    if attempted is not None and (successful is None or attempted > successful) and now - attempted < 60:
                        continue
                self._cursor[kind] = (index + 1) % len(codes)
                self._attempt[key] = now
                self.result.emit(_result(request, "progress", stage=kind, symbol=code))
                try:
                    values = getattr(self._provider, method_name)([code])
                    if values.get(code):
                        if self._stopping():
                            return
                        persisted = False
                        if kind == "daily" and self._bar_sink is not None:
                            # Publishing only committed bars keeps the GUI
                            # cache and the durable research dataset consistent.
                            self._bar_sink(code, values[code])
                            persisted = True
                        self._success[key] = self._clock()
                        self.result.emit(_result(request, "history", stage=kind, symbol=code,
                                                 bar_persisted=persisted, **{output_key: values}))
                    else:
                        self.result.emit(_result(request, "history", stage=kind, symbol=code,
                            errors=[{"stage": kind, "code": code, "message": "未返回有效数据，保留已有缓存并稍后重试"}]))
                except Exception as exc:
                    self.result.emit(_result(request, "history", stage=kind, symbol=code,
                        errors=[{"stage": kind, "code": code, "message": f"{type(exc).__name__}: {exc}"}]))
                count += 1
                handled += 1
                if not request["force"] and handled >= self._batch_size:
                    break


class MarketDataCoordinator(QObject):
    """GUI-thread facade with one worker and at most one coalesced pending job.

    ``is_running`` describes the worker thread's lifetime; ``busy`` describes a
    request in flight. ``shutdown`` is asynchronous: await ``closed`` before
    destroying this coordinator/its parent. HTTP calls finish or time out; no
    forceful thread termination is used.
    """
    result_ready = Signal(object)
    error = Signal(str)
    idle = Signal()
    closed = Signal()
    _dispatch = Signal(object)
    _stop = Signal()

    def __init__(self, provider_factory: Callable, parent=None, *, watch_fetcher=None,
                 history_batch_size=4, clock=time.monotonic, bar_sink=None):
        super().__init__(parent)
        self._serial = 0
        self._active = None
        self._pending = None
        self._closing = False
        self._stop_event = threading.Event()
        self._history_yield = threading.Event()
        self._thread = QThread(self)
        self._worker = _MarketWorker(provider_factory, watch_fetcher or fetch_watch_rows,
                                     self._stop_event, self._history_yield, history_batch_size, clock, bar_sink)
        self._worker.moveToThread(self._thread)
        self._dispatch.connect(self._worker.execute, Qt.ConnectionType.QueuedConnection)
        self._stop.connect(self._worker.stop, Qt.ConnectionType.QueuedConnection)
        self._worker.result.connect(self._on_result, Qt.ConnectionType.QueuedConnection)
        self._worker.completed.connect(self._on_completed, Qt.ConnectionType.QueuedConnection)
        self._thread.finished.connect(self._worker.deleteLater)
        self._thread.finished.connect(self._on_closed, Qt.ConnectionType.QueuedConnection)
        self._thread.start()

    @property
    def busy(self):
        return self._active is not None

    @property
    def is_running(self):
        return self._thread.isRunning()

    def request(self, codes, *, force=False, include_history=True, watch_request=None,
                daily_codes=None, flow_codes=None, intraday_codes=None):
        if self._closing:
            return None
        self._serial += 1
        codes = _codes(codes)
        request = {"request_id": self._serial, "codes": codes, "force": bool(force),
                   "include_history": bool(include_history),
                   "daily_codes": _codes(codes if daily_codes is None else daily_codes),
                   "flow_codes": _codes([code for code in codes if not code.startswith("hk")] if flow_codes is None else flow_codes),
                   "intraday_codes": _codes(codes if intraday_codes is None else intraday_codes),
                   "watch_request": deepcopy(watch_request)}
        if not request["include_history"]:
            for key in ("daily_codes", "flow_codes", "intraday_codes"):
                request[key] = []
        if request["watch_request"] is not None:
            request["watch_request"]["codes"] = _codes(request["watch_request"].get("codes", []))
        if self._active is not None:
            # Carry forward an interrupted history universe; an incoming narrow
            # watch-only request must not silently drop its unfinished symbols.
            self._pending = _merge(self._pending or self._active, request)
            self._history_yield.set()
        else:
            self._start(request)
        return request["request_id"]

    def _start(self, request):
        self._active = request
        self._history_yield.clear()
        self._dispatch.emit(deepcopy(request))

    @Slot(object)
    def _on_result(self, result):
        if self._closing:
            return
        self.result_ready.emit(result)
        for item in result.get("errors", []):
            self.error.emit(f"{item.get('stage', '')} {item.get('code', '')}: {item.get('message', '')}")

    @Slot(int)
    def _on_completed(self, request_id):
        completed = self._active
        self._active = None
        if self._closing:
            return
        pending, self._pending = self._pending, None
        if pending is not None:
            self._start(pending)
        # A receiver can request new work from its completion slot. Resolve the
        # queued job before emitting and inspect state again before saying idle.
        self.result_ready.emit(_result(completed, "complete"))
        if self._active is None:
            self.idle.emit()

    def shutdown(self):
        if self._closing:
            return
        self._closing = True
        self._pending = None
        self._stop_event.set()
        self._thread.requestInterruption()
        self._stop.emit()

    @Slot()
    def _on_closed(self):
        self._active = None
        self.closed.emit()
