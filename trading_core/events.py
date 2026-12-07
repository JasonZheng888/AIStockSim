"""Actual VeighNa event dispatcher, vendored at a fixed upstream commit.

No vnpy installation, gateway, account, Qt version change, or network import is
needed. See third_party/vnpy_event/SOURCE.json and LICENSE for provenance.

Integration contract: register handlers before starting; catch exceptions at
application-handler boundaries; marshal UI updates with queued Qt signals.
Drain durable work with an acknowledged barrier before calling stop(). A stopped
instance cannot be restarted: construct a new engine. Do not stop from its own
worker thread. These are the upstream engine's behaviours, not hidden changes.
"""

from third_party.vnpy_event import EVENT_TIMER, Event, EventEngine

__all__ = ["Event", "EventEngine", "EVENT_TIMER"]
