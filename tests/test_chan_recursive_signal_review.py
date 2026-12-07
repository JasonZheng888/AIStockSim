"""Independent regressions from frozen real recursive signal review.

The raw range at declared 5m precision includes each physical boundary bar's
whole observed wick. It cannot claim the intrabar ordering of finer data.
"""
from copy import deepcopy
from datetime import date, timedelta
import unittest

from chan_movements import analyze_completed_movements, base_segments_as_units


def complete_atoms(prices):
    begin = date(2025, 1, 1)
    return [dict(id=f"signal-review-{i}", index=i, level=-1,
                 kind="precision_segment", direction="up" if b > a else "down",
                 start_price=a, end_price=b, low=min(a, b), high=max(a, b),
                 start_date=(begin + timedelta(days=2 * i)).isoformat(),
                 end_date=(begin + timedelta(days=2 * i + 2)).isoformat(),
                 confirmed_date=(begin + timedelta(days=2 * i + 3)).isoformat(),
                 completed=True, status="confirmed_as_observed",
                 components=[f"external-reviewed-atom-{i}"],
                 evidence=dict(synthetic=True, completion_rule="external_complete_fixture"))
            for i, (a, b) in enumerate(zip(prices, prices[1:]))]


class RecursiveSignalRangeReviewTests(unittest.TestCase):
    def test_atom_full_raw_range_includes_physical_boundary_wicks_but_no_future_spike(self):
        # Conversion consumes already completed segment/pen evidence. This
        # fixture isolates conversion range loss; it does not test pen drawing.
        strokes = complete_atoms([10, 20, 12, 18])
        for stroke in strokes:
            stroke.update(provisional=False, locked_date="2025-01-09")
        segment = dict(status="confirmed_as_observed", kind="external_reviewed_complete_segment",
                       direction="up", start_date="2025-01-01", end_date="2025-01-07",
                       confirmed_date="2025-01-09", start_price=10, end_price=18,
                       source_strokes=[0, 1, 2])
        ranges = [(10, 9.5, 10.5), (15, 14, 16), (20, 19.5, 20.5),
                  (13, 8.5, 21.5), (12, 11.5, 12.5), (16, 15, 17),
                  (18, 17.5, 23), (50, 1, 100), (40, 2, 80)]
        bars = [dict(date=f"2025-01-{i + 1:02d}", open=p, close=p,
                     low=low, high=high, volume=1000)
                for i, (p, low, high) in enumerate(ranges)]
        original = deepcopy((segment, strokes, bars))
        atom = base_segments_as_units({"segments": [segment]}, strokes, bars)[0]
        self.assertEqual((atom["low"], atom["high"]), (8.5, 23),
                         "Raw intermediate and whole boundary-bar extremes belong to the physical range")
        self.assertEqual((atom["start_price"], atom["end_price"]), (10, 18),
                         "A raw wick must not move the declared physical endpoint")
        self.assertEqual(atom["end_date"], "2025-01-07")
        self.assertEqual(atom["confirmed_date"], "2025-01-09")
        self.assertEqual((atom["range_observations"]["first_bar"], atom["range_observations"]["last_bar"]),
                         ("2025-01-01", "2025-01-07"))
        self.assertEqual((segment, strokes, bars), original)

        prefix_atom = base_segments_as_units({"segments": [segment]}, strokes, bars[:7])[0]
        self.assertEqual((atom["low"], atom["high"]), (prefix_atom["low"], prefix_atom["high"]),
                         "The observed post-end departure/confirmation spike must not enter the old body")
        fallback = base_segments_as_units({"segments": [segment]}, strokes)[0]
        self.assertEqual((fallback["low"], fallback["high"]), (10, 20),
                         "Without raw bars the fixture can supply only declared pen endpoint ranges")
        self.assertIn("without_original_OHLC", fallback["range_basis"],
                      "A missing-raw fallback must disclose its narrower evidence basis")
        self.assertNotIn("range_observations", fallback)

    def test_failed_return_becoming_opposite_departure_cannot_extend_old_center_end(self):
        # Up departure 16->30 fails its first return 30->11, which itself
        # becomes the down departure. Unit5 is not an old-centre member.
        # Its end cannot become the centre end in a body sealed after unit4.
        for mirror in (False, True):
            prices = [10, 20, 12, 18, 16, 30, 11, 11.5]
            if mirror:
                prices = [100 - p for p in prices]
            units = complete_atoms(prices)
            full = analyze_completed_movements(units, level=0)
            first = full["completed"][0]
            self.assertEqual(first["component_indices"], [0, 1, 2, 3, 4])
            self.assertEqual(first["end_date"], units[4]["end_date"])
            center = first["centers"][0]
            owned = center["component_indices"] + center["extension_indices"]
            self.assertNotIn(5, owned)
            self.assertEqual(center["end_date"], max(units[i]["end_date"] for i in owned),
                             "Centre physical end must follow its owned constituents")
            self.assertLessEqual(center["end_date"], first["physical_end_date"])
            self.assertGreater(first["confirmed_date"], first["physical_end_date"])


if __name__ == "__main__":
    unittest.main()
