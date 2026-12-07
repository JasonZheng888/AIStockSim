"""Independent completion partitions, real information time, and ownership."""
from copy import deepcopy
from datetime import date, timedelta
import random
import unittest

from chan_movements import analyze_completed_movements
from chan_recursive import analyze_recursive_chan, recursive_signals


def atoms(prices, *, level=-1, same_known=False):
    begin = date(2025, 1, 1)
    return [dict(id=f"completion-{level}-{i}", index=i, level=level,
                 kind="precision_segment" if level == -1 else "consolidation",
                 direction="up" if b > a else "down", start_price=a, end_price=b,
                 low=min(a, b), high=max(a, b),
                 start_date=(begin + timedelta(days=2 * i)).isoformat(),
                 end_date=(begin + timedelta(days=2 * i + 2)).isoformat(),
                 confirmed_date=(begin + timedelta(days=2 * len(prices) + 1 if same_known else 2 * i + 3)).isoformat(),
                 completed=True, status="confirmed_as_observed", components=[f"external-source-{i}"],
                 centers=[] if level == -1 else [dict(id=f"external-completed-center-{i}")])
            for i, (a, b) in enumerate(zip(prices, prices[1:]))]


def early(source, **kwargs):
    return analyze_completed_movements(source, completion_policy="first_completed_return", **kwargs)


class FirstCompletedReturnTests(unittest.TestCase):
    def test_external_forward_return_seals_a_complete_body_at_actual_return_time(self):
        for mirror in (False, True):
            prices = [10, 20, 12, 18, 16, 30, 25]
            source = atoms([100 - p for p in prices] if mirror else prices)
            original = deepcopy(source)
            self.assertFalse(early(source[:-1])["completed"])
            result = early(source)
            first = result["completed"][0]
            self.assertEqual(first["component_indices"], [0, 1, 2, 3])
            self.assertEqual(first["end_date"], source[3]["end_date"])
            self.assertEqual(first["end_price"], source[3]["end_price"])
            self.assertEqual(first["confirmed_date"], source[5]["confirmed_date"])
            self.assertTrue(set(first["centers"][0]["component_ids"]).issubset(first["components"]))
            proof = first["completion_evidence"]
            self.assertEqual(proof["rule"], "first_completed_return_outside_single_center")
            self.assertFalse(proof["departure_in_physical_body"])
            self.assertNotIn(source[4]["id"], first["components"])
            self.assertFalse(analyze_completed_movements(source)["completed"], "Old forward-retaining baseline remains available")
            self.assertEqual(source, original)

    def test_seed_departure_remains_in_its_three_constituent_center(self):
        for mirror in (False, True):
            prices = [10, 20, 12, 25, 22]
            source = atoms([100 - p for p in prices] if mirror else prices)
            self.assertFalse(early(source[:-1])["completed"])
            result = early(source)
            first = result["completed"][0]
            self.assertEqual(first["component_indices"], [0, 1, 2])
            self.assertEqual(first["components"], [u["id"] for u in source[:3]])
            self.assertEqual(first["end_date"], source[2]["end_date"])
            self.assertEqual(first["end_price"], source[2]["end_price"])
            self.assertEqual(first["confirmed_date"], source[3]["confirmed_date"])
            self.assertTrue(first["completion_evidence"]["seed_constituent_departure"])
            self.assertTrue(first["completion_evidence"]["departure_in_physical_body"])
            self.assertEqual(result["pending"]["component_ids"], [source[3]["id"]])
            self.assertFalse(analyze_completed_movements(result["completed"], level=1)["centers"])

    def test_full_return_range_controls_break_and_edge_equality_is_allowed(self):
        for mirror in (False, True):
            for delta, succeeds in ((0, True), (-.001, False)):
                source = atoms([10, 20, 12, 25, 22])
                source[-1]["low"] = 20 + delta
                if mirror:
                    for unit in source:
                        unit["start_price"], unit["end_price"] = 100 - unit["start_price"], 100 - unit["end_price"]
                        unit["low"], unit["high"] = 100 - unit["high"], 100 - unit["low"]
                        unit["direction"] = "down" if unit["direction"] == "up" else "up"
                result = early(source)
                self.assertEqual(bool(result["completed"]), succeeds, (mirror, delta))
                self.assertEqual(result["retest_history"][0]["successful"], succeeds)

    def test_new_center_excludes_entering_A_while_body_keeps_the_connector(self):
        source = atoms([10, 20, 12, 18, 16, 30, 25, 28, 26, 32, 15, 17])
        result = early(source)
        second = result["centers"][1]
        self.assertEqual(second["component_indices"], [5, 6, 7])
        self.assertNotIn(4, second["component_indices"])
        self.assertEqual(result["completed"][1]["component_indices"][0], 4)
        self.assertGreater(second["range_low"], result["centers"][0]["range_high"])

    def test_trend_context_is_preserved_without_becoming_another_parent_supply(self):
        source = atoms([10, 20, 12, 18, 16, 30, 25, 28, 26, 32, 15, 17])
        old = analyze_completed_movements(source)
        result = early(source)
        self.assertTrue(any(m["kind"] == "trend" for m in old["completed"]))
        self.assertTrue(all(m["kind"] == "consolidation" for m in result["completed"]))
        context = result["trend_context"]
        self.assertFalse(context["higher_input_allowed"])
        self.assertFalse(context["signal_source"])
        self.assertNotIn("completed", context)
        with self.assertRaisesRegex(ValueError, "Observational trend context"):
            recursive_signals(context, result["completed"], [])
        self.assertEqual(context["movement_history"], old["movement_history"])
        self.assertTrue(any(e["movement"]["kind"] == "trend" for e in context["movement_history"]))
        primary_indices = [i for m in result["completed"] for i in m["component_indices"]]
        self.assertEqual(primary_indices, list(range(primary_indices[-1] + 1)))
        upper = early(result["completed"], level=1)
        self.assertFalse(upper["centers"], "Two completed lower types do not manufacture a parent centre")

    def test_overlapping_full_range_stays_an_expansion_observation(self):
        source = atoms([10, 30, 12, 18, 16, 32, 25, 28, 26, 34, 15, 17])
        result = early(source)
        self.assertTrue(result["trend_context"]["expansion_history"])
        self.assertFalse(any(m["kind"] == "trend" for m in result["completed"]))
        self.assertFalse(early(result["completed"], level=1)["centers"])

    def test_completed_supply_and_all_observed_journals_are_prefix_immutable(self):
        paths = ([10, 20, 12, 25, 22, 28, 24, 30, 15, 18],
                 [10, 20, 12, 18, 16, 30, 25, 28, 26, 32, 15, 17],
                 [10, 30, 12, 18, 16, 32, 25, 28, 26, 34, 15, 17],
                 [10, 20, 12, 18, 16, 32, 16, 28, 26, 30, 27, 34, 31, 33, 24, 25, 22])
        fields = ("movement_history", "center_history", "retest_history", "candidate_history", "divergence_history", "expansion_history")
        for prices in paths:
            for mirror in (False, True):
                for tied in (False, True):
                    source = atoms([100 - p for p in prices] if mirror else prices, same_known=tied)
                    full = early(source)
                    # Tied component completion is observed as a whole batch.
                    for cutoff in sorted({u["confirmed_date"] for u in source}):
                        prefix = early([u for u in source if u["confirmed_date"] <= cutoff])
                        self.assertEqual(prefix["completed"], [m for m in full["completed"] if m["confirmed_date"] <= cutoff])
                        for field in fields:
                            self.assertEqual(prefix[field], [e for e in full[field] if e["confirmed_date"] <= cutoff], field)
                            self.assertEqual(prefix["trend_context"][field] if field in prefix["trend_context"] else [],
                                             [e for e in full["trend_context"].get(field, []) if e["confirmed_date"] <= cutoff], field)

    def test_random_continuous_primary_supply_can_recurse_without_duplicates(self):
        rng = random.Random(71)
        prices = [100]
        for i in range(240):
            prices.append(max(10, prices[-1] + (1 if i % 2 == 0 else -1) * rng.randint(2, 25)))
        source = atoms(prices)
        for unit in source:
            unit["index"] += 49
        first = early(source)
        self.assertGreaterEqual(len(first["completed"]), 3)
        for lower, current in zip(first["completed"], first["completed"][1:]):
            self.assertEqual(lower["end_date"], current["start_date"])
            self.assertEqual(lower["end_price"], current["start_price"])
            self.assertEqual(lower["component_indices"][-1] + 1, current["component_indices"][0])
        all_indices = [i for m in first["completed"] for i in m["component_indices"]]
        self.assertEqual(all_indices, list(range(49, all_indices[-1] + 1)))
        second = early(first["completed"], level=1)
        self.assertTrue(second["centers"])
        early(second["completed"], level=2)

    def test_declared_partition_supplies_cannot_be_spliced_together(self):
        source = atoms([10, 20, 12, 18, 16, 30, 25, 28, 26, 32, 15, 17])
        supply = early(source)["completed"]
        mixed = deepcopy(supply)
        mixed[1].pop("completion_policy")
        mixed[1]["scope"] = "directional_reversal_completion_subset"
        with self.assertRaisesRegex(ValueError, "different partition policies"):
            early(mixed, level=1)

    def test_new_signal_scope_identity_and_model_match_its_primary_partition(self):
        lower = atoms([10, 20, 15], level=0)
        proof = dict(classification="trend", direction="up", C=lower[0],
                     completed_comparable_types=True, previous_center={})
        begin = date(2025, 1, 1)
        bars = [dict(date=(begin + timedelta(days=i)).isoformat(), open=15, high=15, low=15, close=15)
                for i in range(10)]
        base = dict(level=1, divergence_history=[dict(confirmed_date=lower[0]["confirmed_date"], evidence=proof)], retest_history=[])
        old = recursive_signals(base, lower, bars)["signal_history"][0]
        new = recursive_signals({**base, "completion_policy": "first_completed_return",
                                 "scope": "first_completed_return_partition_subset"}, lower, bars)["signal_history"][0]
        self.assertEqual(old["model"], "recursive_completed_subset")
        self.assertEqual(new["model"], "recursive_first_return_subset")
        self.assertNotEqual(old["signal_id"], new["signal_id"])
        self.assertIn("first_completed_return", new["signal_id"])
        self.assertEqual(new["completion_scope"], "first_completed_return_partition_subset")

    def test_producer_default_is_legacy_and_recursive_default_is_explicit_new_policy(self):
        self.assertEqual(analyze_completed_movements([]), analyze_completed_movements([], completion_policy="preserve_trend"))
        self.assertEqual(analyze_recursive_chan([])["model"], "recursive_first_return_subset")
        self.assertEqual(analyze_recursive_chan([], completion_policy="preserve_trend")["model"], "recursive_completed_subset")
        with self.assertRaisesRegex(ValueError, "Unknown movement completion policy"):
            analyze_completed_movements([], completion_policy="unknown")
        self.assertEqual(analyze_recursive_chan([], completion_policy="unknown")["status"], "data_error")


if __name__ == "__main__":
    unittest.main()
