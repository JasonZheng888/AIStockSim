"""Feature fractals, both gap cases, candidate extension and causal journals."""

import unittest
import json
from datetime import date, timedelta
from pathlib import Path

from chan_strategy import analyze_chan
from chan_segments import analyze_segments
from test_chan_strategy import bars_from_prices, swing_prices


def locked_strokes(prices):
    return [dict(index=index, direction="up" if b > a else "down", low=min(a, b), high=max(a, b),
                 start_price=a, end_price=b,
                 start_date=(date(2025, 1, 1) + timedelta(days=index)).isoformat(),
                 end_date=(date(2025, 1, 1) + timedelta(days=index + 1)).isoformat(),
                 locked_date=(date(2025, 1, 1) + timedelta(days=index + 2)).isoformat(), provisional=False)
            for index, (a, b) in enumerate(zip(prices, prices[1:]))]


class ChanSegmentTests(unittest.TestCase):
    def assert_journal_prefixes(self, strokes):
        full = analyze_segments(strokes)
        for end in range(1, len(strokes) + 1):
            actual = analyze_segments(strokes[:end])
            for field in ("segments", "history"):
                self.assertEqual(actual[field], [entry for entry in full[field]
                                                if entry["confirmed_date"] <= strokes[end - 1]["locked_date"]])
        for left, right in zip(full["segments"], full["segments"][1:]):
            self.assertEqual(left["end_pivot"], right["start_stroke"])
            self.assertEqual(left["end_date"], right["start_date"])
            self.assertEqual(left["end_price"], right["start_price"])
            self.assertNotEqual(left["direction"], right["direction"])
        return full

    def test_cross_boundary_containment_needs_completed_opposite_segment_not_three_pens(self):
        # The second opposite feature contains the first across the potential
        # boundary. Reducing them together leaves bootstrap with no decisive
        # original fractal. The independently completed reverse segment is the
        # evidence; crossing the start with one pen/three pens is insufficient.
        pivots = [10, 20, 15, 25, 5, 12, 2, 7, 1, 9, 3, 8]
        for mirror in (False, True):
            strokes = locked_strokes([100 - p for p in pivots] if mirror else pivots)
            self.assertFalse(analyze_segments(strokes[:6])["segments"])
            self.assertFalse(analyze_segments(strokes, _allow_recovery=False)["segments"])
            full = self.assert_journal_prefixes(strokes)
            body, opposite = full["segments"][:2]
            self.assertEqual((body["start_stroke"], body["end_pivot"], opposite["start_stroke"]), (0, 3, 3))
            self.assertEqual(body["kind"], "completed_opposite_segment_break_subset")
            self.assertEqual(body["confirmed_date"], opposite["confirmed_date"])
            self.assertEqual(body["opposite_segment_proof"]["feature_sources"], opposite["feature_sources"])
            self.assertTrue(all(index >= 3 for group in opposite["feature_sources"] for index in group))
            self.assertEqual(body["end_price"] > body["start_price"], not mirror)

    def test_recovery_candidate_extends_only_on_break_of_full_body_range(self):
        pivots = [10, 20, 15, 25, 5, 30, 16, 22, 2, 20, 6, 21, 8]
        for mirror in (False, True):
            strokes = locked_strokes([100 - p for p in pivots] if mirror else pivots)
            full = self.assert_journal_prefixes(strokes)
            original = full["segments"][0]
            self.assertEqual((original["start_stroke"], original["end_pivot"]), (0, 5))
            self.assertEqual(original["kind"], "completed_opposite_segment_break_subset")
            invalid = [entry for entry in full["history"] if entry["status"] == "boundary_candidate_invalidated"]
            self.assertEqual(invalid[0]["end_pivot"], 3)
            self.assertEqual(invalid[0]["observed_stroke"], 4)
            self.assertEqual(invalid[0]["confirmed_date"], strokes[4]["locked_date"])
            self.assertNotIn(3, [segment["end_pivot"] for segment in full["segments"]])

    def test_internal_extreme_does_not_replace_physical_endpoint_or_extend_candidate(self):
        # B ends at110 though its actual high is111. The rebound to110.5
        # exceeds the endpoint but not B's whole range: it must not move B/C.
        pivots = [100, 111, 109, 110, 90, 110.5, 80, 100, 82, 105, 84]
        for mirror in (False, True):
            strokes = locked_strokes([300 - p for p in pivots] if mirror else pivots)
            full = self.assert_journal_prefixes(strokes)
            body, opposite = full["segments"][:2]
            self.assertEqual((body["end_pivot"], opposite["start_stroke"]), (3, 3))
            self.assertEqual(body["end_price"], 190 if mirror else 110)
            self.assertEqual(body["body_low"] if mirror else body["body_high"], 189 if mirror else 111)
            self.assertFalse(any(e["status"] == "boundary_candidate_invalidated" and e["end_pivot"] == 3
                                 for e in full["history"]))

    def test_real_shenghe_recovery_preserves_previous_segment_and_actual_known_time(self):
        self.assert_real_recovery("sh688820", 181, (200, 203, 214), "2026-07-22 13:40", 174.1, 194.48, 119.0)

    def test_real_zhongji_recovery_preserves_previous_segment_and_actual_known_time(self):
        self.assert_real_recovery("sz300308", 508, (527, 530, 549), "2025-05-08 09:55", 85.34, 81.26, 89.04)

    def assert_real_recovery(self, code, offset, boundaries, known, start_price, boundary_price, opposite_end):
        fixture = json.loads((Path(__file__).parent / "fixtures" / ("chan_recovery_" + code + ".json")).read_text(encoding="utf-8"))
        self.assertEqual(fixture["original_index_offset"], offset)
        strokes = fixture["strokes"]
        original = analyze_segments(strokes, _allow_recovery=False)
        full = self.assert_journal_prefixes(strokes)
        # This was a restart after a previously locked segment; the earlier
        # complete journal entry itself must remain byte-for-byte identical.
        self.assertEqual(full["segments"][0], original["segments"][0])
        before = analyze_segments([s for s in strokes if s["locked_date"] < known])
        self.assertEqual(before["segments"], original["segments"])
        body, opposite = full["segments"][1:3]
        self.assertEqual((body["start_stroke"] + offset, body["end_pivot"] + offset,
                          opposite["end_pivot"] + offset), boundaries)
        self.assertEqual((body["confirmed_date"], opposite["confirmed_date"]), (known, known))
        self.assertAlmostEqual(body["start_price"], start_price, places=4)
        self.assertAlmostEqual(body["end_price"], boundary_price, places=4)
        self.assertAlmostEqual(opposite["end_price"], opposite_end, places=4)
        self.assertEqual(body["opposite_segment_proof"]["confirmed_date"], known)
        self.assertTrue(all(index >= body["end_pivot"] for group in opposite["feature_sources"] for index in group))
        for segment in full["segments"]:
            self.assertTrue(all(strokes[index]["locked_date"] <= segment["confirmed_date"] for index in segment["source_strokes"]))

    def test_each_subsequent_confirmed_segment_has_initial_three_stroke_overlap(self):
        # Three successive segments, with standard-feature containment in the
        # first one. Assert the geometric invariant after each boundary reset.
        pivots = [100, 111, 109, 110, 100, 103, 102, 119, 113, 121, 112,
                  126, 114, 132, 123, 141, 138, 157, 143, 159, 146, 158,
                  145, 153, 140, 146, 142, 159, 143, 150, 133]
        for mirror in (False, True):
            prices = [300 - p for p in pivots] if mirror else pivots
            strokes = []
            for index, (a, b) in enumerate(zip(prices, prices[1:])):
                strokes.append({"index": index, "direction": "up" if b > a else "down",
                                "low": min(a, b), "high": max(a, b),
                                "start_price": a, "end_price": b,
                                "start_date": (date(2025, 1, 1) + timedelta(days=index)).isoformat(),
                                "end_date": (date(2025, 1, 1) + timedelta(days=index + 1)).isoformat(),
                                "locked_date": (date(2025, 1, 1) + timedelta(days=index + 2)).isoformat(),
                                "provisional": False})
            result = analyze_segments(strokes)
            self.assertEqual([(item["start_stroke"], item["end_pivot"]) for item in result["segments"]], [(0, 19), (19, 24), (24, 27)])
            for segment in result["segments"]:
                first = segment["start_stroke"]
                triple = strokes[first:first + 3]
                self.assertLess(max(item["low"] for item in triple), min(item["high"] for item in triple))

    def test_three_overlapping_strokes_alone_do_not_confirm_segment(self):
        result = analyze_chan(bars_from_prices(swing_prices([10, 15, 12, 20, 14])))
        self.assertEqual(result["structures"]["segments"], [])

    def test_no_gap_feature_fractal_confirms_only_after_right_feature_locked(self):
        prices = swing_prices([10, 15, 12, 20, 14, 18, 11, 17])
        for mirror in (False, True):
            rows = bars_from_prices([40 - p for p in prices] if mirror else prices)
            self.assertEqual(analyze_chan(rows[:-1])["structures"]["segments"], [])
            result = analyze_chan(rows)
            self.assertEqual(len(result["structures"]["segments"]), 1)
            segment = result["structures"]["segments"][0]
            self.assertEqual(segment["direction"], "down" if mirror else "up")
            self.assertEqual(segment["source_strokes"], [0, 1, 2])
            self.assertEqual(segment["feature_sources"], [[1], [3], [5]])
            self.assertEqual(segment["confirmed_date"], rows[-1]["date"])
            self.assertLess(segment["end_date"], segment["confirmed_date"])
            self.assertEqual(segment["kind"], "standard_feature_no_gap_subset")

    def test_gap_feature_is_pending_and_never_faked_as_finished_segment(self):
        prices = swing_prices([10, 15, 12, 20, 16, 18, 14, 17, 13, 16])
        for mirror in (False, True):
            rows = bars_from_prices([40 - p for p in prices] if mirror else prices)
            result = analyze_chan(rows)
            self.assertEqual(result["structures"]["segments"], [])
            pending = result["structures"]["segment_pending"]
            self.assertEqual(pending["status"], "pending_gap_confirmation")
            self.assertEqual(pending["end_pivot"], 3)

    def test_reverse_fractal_confirms_gap_without_closing_original_gap(self):
        # Original X features: [12,15], [20,24], [19,23]. Reverse S
        # features: [20,23], [19,22], [20,23], a bottom with low still >15.
        pivots = [10, 15, 12, 24, 20, 23, 19, 22, 20, 23]
        for mirror in (False, True):
            with self.subTest(mirror=mirror):
                strokes = locked_strokes([100 - price for price in pivots] if mirror else pivots)
                before = analyze_segments(strokes[:-1])
                self.assertFalse(before["segments"])
                self.assertEqual(before["pending"]["status"], "pending_gap_confirmation")
                result = analyze_segments(strokes)
                original = result["segments"][0]
                self.assertEqual((original["start_stroke"], original["end_pivot"]), (0, 3))
                self.assertEqual(original["kind"], "standard_feature_gap_reverse_confirmed")
                self.assertEqual(original["feature_sources"], [[1], [3], [5]])
                self.assertEqual(original["reverse_feature_sources"], [[4], [6], [8]])
                self.assertFalse(original["gap_closed_as_of_confirmation"])
                self.assertEqual(original["candidate_confirmed_date"], strokes[5]["locked_date"])
                self.assertEqual(original["confirmed_date"], strokes[8]["locked_date"])
                self.assertLess(original["end_date"], original["confirmed_date"])
                # The reverse no-gap fractal also completes that next segment.
                self.assertEqual([(s["start_stroke"], s["end_pivot"]) for s in result["segments"]], [(0, 3), (3, 6)])
                self.assertEqual(result["segments"][1]["confirmed_date"], strokes[8]["locked_date"])

    def test_reverse_fractals_own_gap_does_not_block_original_confirmation(self):
        pivots = [10, 15, 12, 30, 26, 28, 23, 24.5, 24, 26]
        for mirror in (False, True):
            with self.subTest(mirror=mirror):
                strokes = locked_strokes([100 - price for price in pivots] if mirror else pivots)
                result = analyze_segments(strokes)
                self.assertEqual(len(result["segments"]), 1)
                segment = result["segments"][0]
                self.assertEqual(segment["end_pivot"], 3)
                self.assertFalse(segment["gap_closed_as_of_confirmation"])
                left, middle, _ = segment["reverse_feature_ranges"]
                self.assertTrue(left[1] < middle[0] if mirror else left[0] > middle[1])
                self.assertEqual(result["pending"]["status"], "pending_gap_confirmation")
                self.assertEqual(result["pending"]["start_stroke"], 3)
                self.assertEqual(result["pending"]["end_pivot"], 6)

    def test_filling_price_gap_without_reverse_fractal_does_not_finish_segment(self):
        pivots = [10, 15, 12, 24, 20, 23, 14, 22, 13, 21]
        for mirror in (False, True):
            with self.subTest(mirror=mirror):
                result = analyze_segments(locked_strokes([100 - price for price in pivots] if mirror else pivots))
                self.assertFalse(result["segments"])
                self.assertEqual(result["pending"]["status"], "pending_gap_confirmation")
                self.assertEqual(result["pending"]["end_pivot"], 3)

    def test_new_extreme_invalidates_gap_candidate_then_extends_original_segment(self):
        pivots = [10, 15, 12, 24, 20, 23, 19, 27, 25, 26, 24, 25.5, 24.8, 26]
        for mirror in (False, True):
            with self.subTest(mirror=mirror):
                strokes = locked_strokes([100 - price for price in pivots] if mirror else pivots)
                first_candidate = analyze_segments(strokes[:6])
                self.assertEqual(first_candidate["pending"]["end_pivot"], 3)
                extended = analyze_segments(strokes[:7])
                self.assertFalse(extended["segments"])
                self.assertEqual(extended["pending"]["status"], "forming")
                invalidation = next(item for item in reversed(extended["history"])
                                    if item["status"] == "gap_candidate_invalidated")
                self.assertEqual(invalidation["status"], "gap_candidate_invalidated")
                self.assertEqual(invalidation["end_pivot"], 3)
                self.assertEqual(invalidation["confirmed_date"], strokes[6]["locked_date"])
                later_candidate = analyze_segments(strokes[:10])
                self.assertEqual(later_candidate["pending"]["end_pivot"], 7)
                final = analyze_segments(strokes)
                self.assertEqual((final["segments"][0]["start_stroke"], final["segments"][0]["end_pivot"]), (0, 7))
                self.assertEqual(final["segments"][0]["confirmed_date"], strokes[-1]["locked_date"])
                self.assertNotIn(3, [segment["end_pivot"] for segment in final["segments"]])

    def test_reverse_containment_is_reduced_before_decisive_fractal(self):
        pivots = [10, 15, 12, 30, 20, 23, 19, 24, 18, 22, 17, 21, 18, 22]
        strokes = locked_strokes(pivots)
        pending = analyze_segments(strokes[:9])
        self.assertFalse(pending["segments"])
        self.assertEqual(pending["pending"]["reverse_feature_sources"][0], [4, 6])
        final = analyze_segments(strokes)
        self.assertEqual(final["segments"][0]["reverse_feature_sources"], [[8], [10], [12]])
        self.assertEqual(final["segments"][0]["confirmed_date"], strokes[-1]["locked_date"])

    def test_warmup_cannot_create_up_segment_ending_below_its_start(self):
        pivots = [100, 111, 109, 110, 100, 103, 90, 95, 89, 97, 91, 96, 88, 94]
        for mirror in (False, True):
            with self.subTest(mirror=mirror):
                result = analyze_segments(locked_strokes([300 - price for price in pivots] if mirror else pivots))
                self.assertFalse(result["segments"])
                self.assertEqual(result["pending"]["status"], "pending_direction_geometry")

    def test_gap_transition_journal_and_completed_segments_do_not_repaint_at_any_prefix(self):
        for pivots in ([10, 15, 12, 24, 20, 23, 19, 22, 20, 23],
                       [10, 15, 12, 24, 20, 23, 19, 27, 25, 26, 24, 25.5, 24.8, 26],
                       [10, 15, 12, 30, 26, 28, 23, 24.5, 24, 26, 24.8, 27, 25, 28]):
            for mirror in (False, True):
                strokes = locked_strokes([100 - price for price in pivots] if mirror else pivots)
                full = analyze_segments(strokes)
                for end in range(1, len(strokes) + 1):
                    with self.subTest(pivots=pivots, mirror=mirror, end=end):
                        actual = analyze_segments(strokes[:end])
                        for field in ("segments", "history"):
                            self.assertEqual(actual[field], [item for item in full[field]
                                                            if item["confirmed_date"] <= strokes[end - 1]["locked_date"]])
                        for segment in actual["segments"]:
                            first = segment["start_stroke"]
                            self.assertTrue(segment["end_pivot"] - first >= 3)
                            self.assertEqual((segment["end_pivot"] - first) % 2, 1)
                            triple = strokes[first:first + 3]
                            self.assertLess(max(item["low"] for item in triple), min(item["high"] for item in triple))

    def test_real_bar_prefixes_lock_gap_confirmation_without_using_provisional_pen(self):
        pivots = [10, 15, 12, 24, 20, 23, 19, 22, 20, 23, 21]
        for mirror in (False, True):
            prices = swing_prices(pivots)
            rows = bars_from_prices([100 - price for price in prices] if mirror else prices)
            full = analyze_chan(rows)["structures"]["segments"]
            self.assertTrue(any(item["kind"] == "standard_feature_gap_reverse_confirmed" for item in full))
            for end in range(1, len(rows) + 1):
                with self.subTest(mirror=mirror, end=end):
                    actual = analyze_chan(rows[:end])["structures"]["segments"]
                    self.assertEqual(actual, [item for item in full if item["confirmed_date"] <= rows[end - 1]["date"]])

    def test_later_extension_of_locking_pivot_does_not_delay_old_confirmation(self):
        prices = swing_prices([10, 15, 12, 20, 14, 18, 11, 17])
        before = analyze_chan(bars_from_prices(prices))
        after = analyze_chan(bars_from_prices(prices + [16.6, 18, 17.5]))
        self.assertEqual(after["structures"]["segments"], before["structures"]["segments"])
        self.assertEqual(after["structures"]["strokes"][5]["locked_date"], before["structures"]["strokes"][5]["locked_date"])

    def test_every_prefix_preserves_segment_information_timestamp(self):
        rows = bars_from_prices(swing_prices([10, 15, 12, 20, 14, 18, 11, 17, 9, 13, 8, 12]))
        full = analyze_chan(rows)["structures"]["segments"]
        self.assertTrue(full)
        for end in range(1, len(rows) + 1):
            actual = analyze_chan(rows[:end])["structures"]["segments"]
            self.assertEqual(actual, [segment for segment in full if segment["confirmed_date"] <= rows[end - 1]["date"]])


if __name__ == "__main__":
    unittest.main()
