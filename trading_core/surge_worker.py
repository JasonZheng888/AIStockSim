"""Background minute data for watch-window surge alerts."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta
from threading import Event
from typing import Iterable

from PySide6.QtCore import QObject, QThread, Signal, Slot

from minute_history import local_asof
from trading_core.securities import is_tradable_security, normalize_code
from trading_core.surge_alerts import (
    SURGE_COOLDOWN, SurgeAlert, benchmark_for, evaluate_surge,
    fetch_surge_minutes, target_minute, with_benchmark,
)


_BATCH_SIZE = 8
_MAX_ATTEMPTS = 2
_RETRY_DELAY = timedelta(seconds=9)
_MAX_AGE = timedelta(seconds=70)


class _SurgeBatch(QThread):
    observed = Signal(object)
    referenced = Signal(object)

    def __init__(self, jobs: dict[str, datetime], fetcher, parent) -> None:
        super().__init__(parent)
        self.jobs = jobs
        self.fetcher = fetcher
        self.interrupted = Event()

    def _fetch(self, code):
        if self.interrupted.is_set():
            return []
        try:
            return list(self.fetcher(code))
        except Exception:
            # Watch alerts are best effort. Feed failures do not affect trading
            # or repurpose an incomplete observation as a non-surge result.
            return []

    def run(self) -> None:
        with ThreadPoolExecutor(max_workers=min(6, len(self.jobs))) as pool:
            requests = {pool.submit(self._fetch, code): code for code in self.jobs}
            reference_requests = {}
            waiting = {}
            for result in as_completed(requests):
                if self.interrupted.is_set():
                    return
                code = requests[result]
                end = self.jobs[code]
                complete, alert = evaluate_surge(code, end, result.result())
                if alert is None:
                    self.observed.emit((code, end, complete, None))
                    continue
                reference_code, name = benchmark_for(code)
                alert = with_benchmark(alert, name, [])
                # Deliver the qualifying stock even if another stock or its
                # benchmark is taking longer to respond.
                self.observed.emit((code, end, complete, alert))
                if reference_code not in reference_requests:
                    reference_requests[reference_code] = pool.submit(self._fetch, reference_code)
                    waiting[reference_code] = []
                waiting[reference_code].append(alert)
            for reference_code, request in reference_requests.items():
                if self.interrupted.is_set():
                    return
                bars = request.result()
                for alert in waiting[reference_code]:
                    enriched = with_benchmark(alert, alert.benchmark_name, bars)
                    if enriched.benchmark_gain_pct is not None:
                        self.referenced.emit(enriched)


class SurgeAlertCoordinator(QObject):
    """No network on construction. Requests and durable alert state live in the GUI thread.

    The caller supplies visible watch codes. Pass an empty list to suppress
    delivery from a request already in flight when the window is hidden.
    """
    alert_ready = Signal(object)
    alert_updated = Signal(object)
    closed = Signal()

    def __init__(self, parent=None, *, fetcher=None, clock=None) -> None:
        super().__init__(parent)
        self._fetcher = fetcher or fetch_surge_minutes
        self._clock = clock or local_asof
        self._wanted: set[str] = set()
        self._attempts: dict[str, tuple[datetime, int, datetime]] = {}
        self._completed: dict[str, datetime] = {}
        self._last_alert: dict[str, datetime] = {}
        self._batch: _SurgeBatch | None = None
        self._closing = False

    @property
    def is_running(self) -> bool:
        return self._batch is not None and self._batch.isRunning()

    def seed(self, alerts: Iterable[SurgeAlert]) -> None:
        today = local_asof(self._clock()).date()
        for alert in alerts:
            stamp = local_asof(alert.timestamp)
            previous = self._last_alert.get(alert.code)
            if stamp.date() == today and (previous is None or stamp > previous):
                self._last_alert[alert.code] = stamp

    def request(self, codes: Iterable[str]) -> None:
        if self._closing:
            return
        requested = list(dict.fromkeys(code for raw in codes
                                       if (code := normalize_code(raw)) and is_tradable_security(code)))
        self._wanted = set(requested)
        if self._batch is not None or not requested:
            return
        now = local_asof(self._clock())
        eligible = []
        for code in requested:
            target = target_minute(code, now)
            if target is None or self._completed.get(code) == target:
                continue
            prior = self._last_alert.get(code)
            if prior is not None and target.date() == prior.date() and target - prior < SURGE_COOLDOWN:
                continue
            attempted, count, when = self._attempts.get(code, (None, 0, None))
            if attempted != target:
                count = 0
            if count >= _MAX_ATTEMPTS or (count and now - when < _RETRY_DELAY):
                continue
            eligible.append((count, code, target))

        # Give a first attempt to every eligible row before retrying failures.
        jobs = {}
        for count, code, target in sorted(eligible, key=lambda job: job[0])[:_BATCH_SIZE]:
            self._attempts[code] = target, count + 1, now
            jobs[code] = target
        if not jobs:
            return
        self._batch = _SurgeBatch(jobs, self._fetcher, self)
        self._batch.observed.connect(self._on_observed)
        self._batch.referenced.connect(self._on_reference)
        self._batch.finished.connect(self._collect)
        self._batch.start()

    @Slot(object)
    def _on_observed(self, result):
        code, end, complete, alert = result
        if self._closing or code not in self._wanted:
            return
        if complete:
            self._completed[code] = end
        if alert is None:
            return
        age = local_asof(self._clock()) - alert.timestamp
        if not timedelta(0) <= age <= _MAX_AGE:
            return
        prior = self._last_alert.get(code)
        if prior is not None and alert.timestamp.date() == prior.date() and alert.timestamp - prior < SURGE_COOLDOWN:
            return
        self._last_alert[code] = alert.timestamp
        self.alert_ready.emit(alert)

    @Slot(object)
    def _on_reference(self, alert: SurgeAlert) -> None:
        # Only enrich an initial event this coordinator actually emitted.
        if not self._closing and self._last_alert.get(alert.code) == alert.timestamp:
            self.alert_updated.emit(alert)

    @Slot()
    def _collect(self) -> None:
        batch = self._batch
        self._batch = None
        if batch is None:
            return
        batch.deleteLater()
        if self._closing:
            self.closed.emit()

    def shutdown(self, *, wait_ms: int = 0) -> bool:
        if not self._closing:
            self._closing = True
            self._wanted.clear()
            if self._batch is None:
                self.closed.emit()
            else:
                self._batch.interrupted.set()
        if wait_ms > 0 and self.is_running:
            return self._batch.wait(wait_ms)
        return not self.is_running
