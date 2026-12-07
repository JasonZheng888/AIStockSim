"""Event-driven OMS projection and durable operational journal.

Ledger mutations remain on one owner thread. Immutable committed snapshots
are sent through VeighNa's EventEngine, never back into the cash ledger.
"""
from __future__ import annotations

from copy import deepcopy
from threading import Event as Barrier, Lock, RLock, current_thread

from .events import Event, EventEngine


class TradingEngine:
    def __init__(self, database, *, interval=1):
        self.database = database
        self.event_engine = EventEngine(interval=interval)
        self._orders = {}
        self._trades = set()
        self._lock = Lock()
        self._lifecycle = RLock()
        self._close_lock = Lock()
        self._closed = False
        self._closing = False
        self._subscribers = {}
        self._errors = []
        self._account = None
        self._trade_count = 0
        self.event_engine.register_general(self._handle)
        self.event_engine.start()

    def _handle(self, event):
        # The upstream engine deliberately has no exception boundary. A failed
        # journal write must not kill its dispatch thread or change a fill.
        if event.type == 'engine.barrier':
            try:
                event.data.set()
            except Exception as exc:
                self._record_error(exc)
            return
        if event.type == 'eTimer':
            return
        try:
            self.database.append_event(event.type, event.data)
        except Exception as exc:
            self._record_error(exc)
        with self._lifecycle:
            subscribers = tuple(self._subscribers.get(event.type, ()))
        for handler in subscribers:
            try:
                # A listener cannot revise the committed journal or another
                # listener's event by mutating a nested dictionary/list.
                handler(Event(event.type, deepcopy(event.data)))
            except Exception as exc:
                self._record_error(exc)

    def _record_error(self, exc):
        with self._lock:
            self._errors.append(f'{type(exc).__name__}: {exc}')
            self._errors = self._errors[-20:]

    def register(self, event_type, handler):
        """Register a protected observer; UI observers must queue Qt signals.

Use this hub API, not raw event_engine.register, for application listeners.
        """
        with self._lifecycle:
            if self._closed or self._closing:
                return False
            handlers = self._subscribers.setdefault(event_type, [])
            if handler not in handlers:
                handlers.append(handler)
            return True

    def unregister(self, event_type, handler):
        with self._lifecycle:
            handlers = self._subscribers.get(event_type, [])
            if handler in handlers:
                handlers.remove(handler)
            if not handlers:
                self._subscribers.pop(event_type, None)

    def publish(self, event_type, data):
        if event_type == 'engine.barrier':
            raise ValueError('engine.barrier is reserved for lifecycle operations')
        with self._lifecycle:
            if self._closed or self._closing:
                return False
            self.event_engine.put(Event(event_type, deepcopy(data)))
            return True

    def synchronize(self, data, *, initial=False):
        """Publish only committed changes; do not persist private AI settings."""
        with self._lifecycle:
            if self._closed or self._closing:
                return False
            self._synchronize(data, initial=initial)
            return True

    def _synchronize(self, data, *, initial=False):
        orders = {str(row.get('id')): deepcopy(row) for row in data.get('pending_orders', [])}
        for identity, row in orders.items():
            if initial or self._orders.get(identity) != row:
                self.publish('order.changed', row)
        for identity in self._orders.keys() - orders.keys():
            self.publish('order.removed', {'id': identity})
        self._orders = orders
        trades = data.get('trades', [])
        if len(trades) < self._trade_count:
            self._trades.clear()
        self._trade_count = len(trades)
        for index, trade in enumerate(trades):
            identity = (index, trade.get('time'), trade.get('code'), trade.get('action'), trade.get('qty'))
            if identity not in self._trades:
                self._trades.add(identity)
                if not initial:
                    self.publish('trade.filled', trade)
        account = {key: deepcopy(data.get(key)) for key in ('cash', 'initial_cash', 'lots', 'watchlist')}
        active = [deepcopy(row) for row in orders.values() if row.get('status') == 'ACTIVE']
        frozen_cash = round(sum(float(row.get('limit_price') or 0) * int(row.get('qty') or 0)
                                for row in active if str(row.get('action') or '').upper() == 'BUY'), 2)
        frozen_shares = {}
        for row in active:
            if str(row.get('action') or '').upper() == 'SELL':
                code = str(row.get('code') or '')
                frozen_shares[code] = frozen_shares.get(code, 0) + int(row.get('qty') or 0)
        account.update(active_orders=active, reserved_cash=frozen_cash,
                       available_cash=max(0.0, round(float(account.get('cash') or 0) - frozen_cash, 2)),
                       reserved_sell_qty=frozen_shares, trade_count=len(trades))
        if initial or account != self._account:
            self.publish('account.changed', account)
            self._account = account

    @property
    def errors(self):
        with self._lock:
            return list(self._errors)

    def flush(self, timeout=5):
        if current_thread() is self.event_engine._thread:
            raise RuntimeError('Cannot wait for the event worker from its own handler')
        with self._lifecycle:
            if self._closed:
                return True
            marker = Barrier()
            self.event_engine.put(Event('engine.barrier', marker))
        return marker.wait(timeout)

    def close(self, timeout=5):
        """Stop accepting work, drain accepted events, then stop the dispatcher.

A timeout returns False and leaves the worker alive in a closing state; callers
may retry. It never silently throws away an accepted event by stopping early.
        """
        if current_thread() is self.event_engine._thread:
            raise RuntimeError('Cannot stop the event worker from its own handler')
        with self._close_lock:
            with self._lifecycle:
                if self._closed:
                    return True
                self._closing = True
            if not self.flush(timeout):
                self._record_error(TimeoutError('Event journal did not drain before close timeout; close can be retried'))
                return False
            self.event_engine.stop()
            with self._lifecycle:
                self._closed = True
            return True
