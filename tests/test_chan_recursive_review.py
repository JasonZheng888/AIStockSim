"""Independent book-derived review cases for the conservative recursive model."""
from copy import deepcopy
from datetime import date, timedelta
import json
from pathlib import Path
import random
import unittest

from chan_movements import analyze_completed_movements
from chan_recursive import analyze_recursive_chan, recursive_signals


def synthetic_units(prices):
    begin = date(2025, 1, 1)
    return [dict(id=f"review-unit-{i}", index=i, level=-1, kind="precision_segment",
                 direction="up" if b > a else "down", start_price=a, end_price=b,
                 low=min(a, b), high=max(a, b),
                 start_date=(begin + timedelta(days=2 * i)).isoformat(),
                 end_date=(begin + timedelta(days=2 * i + 2)).isoformat(),
                 confirmed_date=(begin + timedelta(days=2 * i + 3)).isoformat(),
                 completed=True, status="confirmed_as_observed", components=[f"review-source-{i}"],
                 evidence=dict(synthetic=True, completion_rule="synthetic_external_complete"))
            for i, (a, b) in enumerate(zip(prices, prices[1:]))]


class RecursiveIndependentReviewTests(unittest.TestCase):
    def test_shared_extension_cannot_become_independent_active_center_on_failed_partition(self):
        # The return 32->16 is a completed old-centre excursion (unit5), then
        # appears in candidate seed[5,6,7]. Treating that candidate as another
        # independently owned centre makes closure exclude unit5 and fail;
        # appending it anyway poisons all later trend/consolidation closures.
        prices = [10, 20, 12, 18, 16, 32, 16, 28, 26]
        for mirror in (False, True):
            units = synthetic_units([100 - p for p in prices] if mirror else prices)
            original = deepcopy(units)
            result = analyze_completed_movements(units, level=0)
            created = [event["center"] for event in result["center_history"] if event["event"] == "center_created"]
            self.assertEqual(len(created), 1, "A shared-extension candidate cannot be appended as an independently owned centre")
            self.assertEqual(result["centers"][0]["component_indices"], [0, 1, 2])
            self.assertIn(5, result["centers"][0]["extension_indices"])
            self.assertEqual(result["pending"]["center_ids"], [created[0]["id"]])
            self.assertFalse(result["completed"], "An excluded owned extension is not a completed physical body")
            self.assertEqual(units, original)

    def test_failed_shared_partition_keeps_owner_and_later_fresh_center_can_complete(self):
        # After rejecting shared seed[5,6,7], fresh seed[7,8,9] owns no old
        # extension. Its proof can partition at the actual boundary after6.
        # The old bug retained two overlapping centres and then rejected this
        # valid one-centre completion forever as a mixed-range multi-centre body.
        prices = [10, 20, 12, 18, 16, 32, 16, 28, 26, 30, 27]
        fields = ("center_history", "movement_history", "retest_history", "divergence_history",
                  "expansion_history", "candidate_history")
        for mirror in (False, True):
            units = synthetic_units([100 - p for p in prices] if mirror else prices)
            full = analyze_completed_movements(units, level=0)
            self.assertTrue(full["completed"], "A failed candidate partition must not poison a later independent completion")
            first = full["completed"][0]
            self.assertEqual(first["kind"], "consolidation")
            self.assertEqual(first["component_indices"], list(range(7)))
            self.assertEqual(first["physical_end_date"], units[6]["end_date"])
            self.assertEqual(first["end_price"], units[6]["end_price"])
            self.assertEqual(first["confirmed_date"], units[9]["confirmed_date"])
            self.assertEqual(len(first["centers"]), 1)
            self.assertIn(5, first["centers"][0]["extension_indices"])
            self.assertEqual(full["centers"][1]["component_indices"], [7, 8, 9])
            self.assertTrue(set(first["centers"][0]["component_indices"] + first["centers"][0]["extension_indices"]).isdisjoint(
                full["centers"][1]["component_indices"]))
            for length in range(1, len(units) + 1):
                with self.subTest(mirror=mirror, length=length):
                    prefix = analyze_completed_movements(units[:length], level=0)
                    for field in fields:
                        self.assertEqual(prefix[field], [e for e in full[field] if e["confirmed_date"] <= units[length - 1]["confirmed_date"]], field)
                    self.assertEqual(prefix["completed"], [e for e in full["completed"] if e["confirmed_date"] <= units[length - 1]["confirmed_date"]])

    def test_independent_center_ownership_uses_source_indices_with_nonzero_input_start(self):
        # A contiguous excerpt of real atom49 onward is a valid public input.
        # Candidate first_component_index is a local list position; it cannot
        # be compared directly with owned source indices49 onward.
        units = synthetic_units([10, 20, 12, 18, 16, 32, 16, 28, 26, 30, 27])
        reference = analyze_completed_movements(units, level=0)
        shifted = deepcopy(units)
        for unit in shifted:
            unit["index"] += 49
        result = analyze_completed_movements(shifted, level=0)
        self.assertEqual(len(result["completed"]), len(reference["completed"]))
        first = result["completed"][0]
        self.assertEqual(first["component_indices"], list(range(49, 56)))
        self.assertEqual(result["centers"][1]["component_indices"], [56, 57, 58])
        for key in ("physical_end_date", "confirmed_date", "start_price", "end_price", "kind"):
            self.assertEqual(first[key], reference["completed"][0][key])

    def test_real_zhaoyi_shared_atom56_is_pending_then_fresh58_to60_completes(self):
        fixture = json.loads((Path(__file__).parent / "fixtures" / "chan_shared_extension_sh603986.json").read_text(encoding="utf-8"))
        units = fixture["units"]
        original = deepcopy(units)
        known = "2025-07-22 11:00"
        before = analyze_completed_movements([u for u in units if u["confirmed_date"] <= known], level=0)
        self.assertEqual(len(before["centers"]), 1)
        self.assertEqual(before["centers"][0]["component_indices"], [49, 50, 51])
        self.assertIn(56, before["centers"][0]["extension_indices"])
        self.assertFalse(before["completed"])
        pending = before["pending"]["expansion_partition"]
        self.assertEqual(pending["shared_component_indices"], [56])
        self.assertEqual(pending["candidate_center"]["component_indices"], [56, 57, 58])
        self.assertFalse(pending["independent_center_confirmed"])
        full = analyze_completed_movements(units, level=0)
        first = full["completed"][0]
        self.assertEqual(first["component_indices"], list(range(49, 58)))
        self.assertEqual(first["confirmed_date"], "2025-07-29 10:20")
        self.assertEqual(first["physical_end_date"], units[8]["end_date"])
        self.assertIn(56, first["centers"][0]["extension_indices"])
        self.assertEqual(full["centers"][1]["component_indices"], [58, 59, 60])
        self.assertTrue(set(first["centers"][0]["component_indices"] + first["centers"][0]["extension_indices"]).isdisjoint(
            full["centers"][1]["component_indices"]))
        # Several real segments become known together. Test observable time
        # prefixes containing all segments known at that time, never half of
        # the same-bar completion batch.
        for cutoff in sorted({u["confirmed_date"] for u in units}):
            prefix = analyze_completed_movements([u for u in units if u["confirmed_date"] <= cutoff], level=0)
            for field in ("center_history", "movement_history", "retest_history", "divergence_history",
                          "expansion_history", "candidate_history"):
                self.assertEqual(prefix[field], [e for e in full[field] if e["confirmed_date"] <= cutoff], (cutoff, field))
            self.assertEqual(prefix["completed"], [m for m in full["completed"] if m["confirmed_date"] <= cutoff])
        self.assertEqual(units, original)

    def test_three_completed_atoms_create_center_but_do_not_finish_parent(self):
        units = synthetic_units([10, 20, 12, 18])
        result = analyze_completed_movements(units, level=0)
        self.assertEqual(len(result["centers"]), 1)
        self.assertFalse(result["completed"])
        self.assertEqual(result["centers"][0]["ZD"], 12)
        self.assertEqual(result["centers"][0]["ZG"], 18)

    def test_physical_end_contains_center_instead_of_backdating_to_global_extreme(self):
        units = synthetic_units([10, 20, 12, 18, 11, 11.5])
        before = deepcopy(units)
        result = analyze_completed_movements(units, level=0)
        parent = result["completed"][0]
        self.assertEqual(parent["kind"], "consolidation")
        self.assertEqual(parent["end_price"], 18)
        self.assertEqual(parent["high"], 20)
        self.assertEqual(parent["end_date"], units[2]["end_date"])
        self.assertGreaterEqual(parent["confirmed_date"], units[4]["confirmed_date"])
        self.assertEqual(units, before)

    def test_departure_connector_exclusion_allows_disjoint_center_trend(self):
        units = synthetic_units([10, 20, 12, 18, 16, 30, 25, 28, 26, 32, 29, 31, 22, 24, 20])
        result = analyze_completed_movements(units, level=0)
        trend = next(m for m in result["completed"] if m["kind"] == "trend")
        first, second = trend["centers"]
        self.assertEqual(first["range_high"], 20)
        self.assertGreater(second["range_low"], first["range_high"])
        self.assertEqual(trend["direction"], "up")

    def test_separate_cores_with_overlapping_full_ranges_are_expansion_not_trend(self):
        units = synthetic_units([10, 30, 12, 18, 16, 32, 25, 28, 26, 34, 15, 17])
        result = analyze_completed_movements(units, level=0)
        self.assertTrue(result["expansion_history"])
        self.assertFalse(any(m["kind"] == "trend" for m in result["completed"]))
        self.assertTrue(all(m["scope"] == "directional_reversal_completion_subset" for m in result["completed"]))

    def test_midstream_uncompleted_component_cannot_be_skipped_into_completed_parent(self):
        units = synthetic_units([10, 20, 12, 18, 11, 13, 9, 10])
        units[3]["completed"] = False
        try:
            result = analyze_completed_movements(units, level=0)
        except ValueError:
            return  # An explicit invalid-input error is a valid strict policy.
        for movement in result["completed"]:
            ids = movement["component_indices"]
            self.assertTrue(all(b == a + 1 for a, b in zip(ids, ids[1:])), ids)
        self.assertFalse(any(event["successful"] for event in result["retest_history"]),
                         "Skipping an unresolved midstream unit falsely asserts the first completed return")

    def test_completed_objects_keep_actual_information_time_at_every_prefix(self):
        for prices in ([10, 20, 12, 18, 11, 11.5],
                       [10, 20, 12, 18, 16, 30, 25, 28, 26, 32, 29, 31, 22, 24, 20],
                       [10, 30, 12, 18, 16, 32, 25, 28, 26, 34, 15, 17]):
            for mirror in (False, True):
                units = synthetic_units([100 - p for p in prices] if mirror else prices)
                full = analyze_completed_movements(units, level=0)
                for length in range(1, len(units) + 1):
                    with self.subTest(mirror=mirror, length=length):
                        prefix = analyze_completed_movements(units[:length], level=0)
                        self.assertEqual(prefix["completed"], [m for m in full["completed"]
                                                              if m["confirmed_date"] <= units[length - 1]["confirmed_date"]])
                        for movement in prefix["completed"]:
                            self.assertTrue(movement["centers"])
                            self.assertTrue(all(c["end_date"] <= movement["end_date"] for c in movement["centers"]))

    def test_weak_second_buy_below_first_low_is_structurally_allowed(self):
        # Externally completed synthetic L0 types isolate the second-point
        # consumer, independent of how a recursive producer partitions a trend.
        lower = synthetic_units([30, 20, 25, 18, 24])
        for unit in lower:
            unit.update(level=0, kind="consolidation", centers=[{"synthetic": True}])
        proof = {"classification": "trend", "direction": "down", "C": deepcopy(lower[0]),
                 "completed_comparable_types": True, "synthetic_verified_first_point": True}
        level = {"level": 1, "divergence_history": [{"confirmed_date": lower[0]["confirmed_date"],
                                                     "evidence": proof}], "retest_history": []}
        prices = [30, 25, 20, 21, 25, 24, 18, 19, 24, 23]
        bars = [dict(date=(date(2025, 1, 1) + timedelta(days=i)).isoformat(),
                     open=p, high=p, low=p, close=p, volume=1000) for i, p in enumerate(prices)]
        result = recursive_signals(level, lower, bars)
        second = next(s for s in result["signal_history"] if s["kind"] == "second_buy")
        self.assertEqual(second["second_point_strength"], "weak_below_first")
        self.assertEqual(second["stop_price"], 18)
        self.assertEqual(second["confirmed_date"], lower[2]["confirmed_date"])

    def test_native_bar_graph_preserves_completed_types_and_upper_center_information_time(self):
        generator = random.Random(4)
        pivots = [1000]
        for i in range(600):
            pivots.append(pivots[-1] + (1 if i % 2 == 0 else -1) * generator.randint(1, 40))
        prices = [1002, 1001, 1000]
        for a, b in zip(pivots, pivots[1:]):
            prices.extend(a + (b - a) * step / 4 for step in range(1, 5))
        prices.append(prices[-1] + (.5 if prices[-1] < prices[-2] else -.5))
        bars = [dict(date=(date(2020, 1, 1) + timedelta(days=i)).isoformat(),
                     open=p, high=p + .2, low=p - .2, close=p, volume=1000)
                for i, p in enumerate(prices)]
        original = deepcopy(bars)
        full = analyze_recursive_chan(bars)
        self.assertGreaterEqual(len(full["levels"][0]["completed"]), 3)
        self.assertTrue(full["levels"][1]["centers"])
        lookup = {bar["date"]: i + 1 for i, bar in enumerate(bars)}
        cuts = {1, len(bars), *range(100, len(bars), 100)}
        for record in full["movement_history"] + full["center_history"]:
            count = lookup[record["confirmed_date"]]
            cuts.update(n for n in (count - 1, count, count + 1) if 1 <= n <= len(bars))
        for count in sorted(cuts):
            with self.subTest(count=count):
                prefix = analyze_recursive_chan(bars[:count])
                for field in ("movement_history", "center_history", "signal_history", "divergence_history",
                              "candidate_history", "confirmation_history", "expansion_history"):
                    self.assertEqual(prefix[field], [item for item in full[field]
                                                     if item["confirmed_date"] <= bars[count - 1]["date"]], field)
        self.assertEqual(bars, original)


if __name__ == "__main__":
    unittest.main()
