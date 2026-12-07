"""Exercise the real pinned upstream dispatcher, without Qt or a gateway."""

import hashlib
import json
from pathlib import Path
from threading import Event as ThreadEvent, get_ident
import unittest

from trading_core.events import Event, EventEngine


class EventEngineTests(unittest.TestCase):
    def test_actual_upstream_dispatch_order_registration_and_worker_thread(self):
        engine = EventEngine(interval=0.01)
        received, worker_ids = [], []
        done = ThreadEvent()
        main_id = get_ident()

        def specific(event):
            received.append(("specific", event.data))
            worker_ids.append(get_ident())

        def general(event):
            if event.type == "test.event":
                received.append(("general", event.data))
            if event.type == "test.barrier":
                done.set()

        engine.register("test.event", specific)
        engine.register("test.event", specific)  # upstream de-duplicates handler identity
        engine.register_general(general)
        engine.start()
        try:
            engine.put(Event("test.event", 1))
            engine.put(Event("test.event", 2))
            engine.put(Event("test.barrier"))
            self.assertTrue(done.wait(2), "upstream queue did not complete")
            self.assertEqual(received, [("specific", 1), ("general", 1), ("specific", 2), ("general", 2)])
            self.assertTrue(all(worker_id != main_id for worker_id in worker_ids))
        finally:
            engine.stop()

    def test_unregister_leaves_general_listener_available(self):
        engine = EventEngine(interval=0.01)
        called, done = [], ThreadEvent()
        handler = lambda event: called.append(event.data)
        engine.register("test.event", handler)
        engine.unregister("test.event", handler)
        engine.register_general(lambda event: done.set() if event.type == "test.event" else None)
        engine.start()
        try:
            engine.put(Event("test.event", "should not hit removed handler"))
            self.assertTrue(done.wait(2))
            self.assertEqual(called, [])
        finally:
            engine.stop()

    def test_vendored_sources_match_fixed_commit_manifest_and_include_license(self):
        root = Path(__file__).resolve().parents[1] / "third_party" / "vnpy_event"
        manifest = json.loads((root / "SOURCE.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["commit"], "fa5206fe63836f3f8cd1ebd7168fbd19a5e2ff09")
        for item in manifest["files"]:
            self.assertEqual(hashlib.sha256((root / item["path"]).read_bytes()).hexdigest(), item["sha256"])
        license_text = (root / "LICENSE").read_text(encoding="utf-8")
        self.assertIn("Copyright (c) 2015-present, Xiaoyou Chen", license_text)
        self.assertIn("permission notice shall be included", license_text)
        self.assertEqual(EventEngine.__module__, "third_party.vnpy_event.engine")


if __name__ == "__main__":
    unittest.main()
