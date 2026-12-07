"""Minute-source boundary tests use fake transports, never live network/account."""
from datetime import datetime
import hashlib
import json
import unittest
from unittest.mock import patch

import requests
import minute_history as mh


def row(stamp, *, price=10, volume=100, amount=1000):
    return {"date": "2026-09-28 " + stamp, "open": price, "high": price + 1,
            "low": price - 1, "close": price, "volume": volume, "amount": amount}


class Response:
    def __init__(self, payload):
        self.content = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.closed = False

    def raise_for_status(self):
        pass

    def close(self):
        self.closed = True


class Session:
    def __init__(self, results):
        self.results = list(results)
        self.calls = []
        self.responses = []
        self.closed = False

    def get(self, url, **kwargs):
        self.calls.append((url, kwargs))
        result = self.results.pop(0)
        if isinstance(result, Exception):
            raise result
        response = Response(result)
        self.responses.append(response)
        return response

    def close(self):
        self.closed = True


def sina_rows():
    return [{"day": "2026-09-28 " + stamp + ":00", "open": "10", "high": "11", "low": "9",
             "close": "10", "volume": "100", "amount": "1000"} for stamp in ("10:00", "10:30", "11:00")]


def yahoo_rows(stamps):
    values = {key: [] for key in ("open", "high", "low", "close", "volume")}
    times = []
    for stamp in stamps:
        times.append(int(datetime.fromisoformat("2026-09-28T" + stamp).replace(tzinfo=mh.LOCAL).timestamp()))
        null = stamp in ("12:00", "12:30")
        for key in values:
            values[key].append(None if null else (100 if key == "volume" else 10))
    return {"chart": {"result": [{"meta": {"exchangeTimezoneName": "Asia/Hong_Kong", "dataGranularity": "30m"},
                                  "timestamp": times, "indicators": {"quote": [values]}}]}}


class MinuteHistoryTests(unittest.TestCase):
    def setUp(self):
        self.backoff = patch.object(mh, "_eastmoney_backoff", (0.0, ""))
        self.backoff.start()

    def tearDown(self):
        self.backoff.stop()

    def test_completed_end_boundary_and_cn_lunch_grid(self):
        rows, quality = mh.validate_completed_bars([row("10:00"), row("10:30")], "sh600000", "30m", "2026-09-28 10:10")
        self.assertEqual([r["date"] for r in rows], ["2026-09-28 10:00"])
        self.assertEqual(quality["excluded_unclosed_or_future"], ["2026-09-28 10:30"])
        rows, quality = mh.validate_completed_bars([row("11:30"), row("12:00"), row("13:30")], "sh600000", "30m", "2026-09-28 17:00")
        self.assertEqual([r["date"] for r in rows], ["2026-09-28 13:30"])
        self.assertEqual(quality["valid_prefix_discarded"], 1)

    def test_invalid_middle_bar_never_splices_two_valid_sides(self):
        for change in ({"low": 12}, {"open": 0}, {"volume": -1}, {"volume": float("nan")}, {"amount": float("inf")}, {"date": "bad-date"}):
            with self.subTest(change=change):
                bars, quality = mh.validate_completed_bars([row("10:00"), {**row("10:30"), **change}, row("11:00")],
                                                           "sh600000", "30m", "2026-09-28 17:00")
                self.assertEqual([r["date"] for r in bars], ["2026-09-28 11:00"])
                self.assertTrue(quality["invalid_rows"])

    def test_unknown_amount_allowed_only_when_declared_optional(self):
        rows, quality = mh.validate_completed_bars([row("10:00", amount=None)], "hk01810", "30m", "2026-09-28 17:00", amount_optional=True)
        self.assertEqual(len(rows), 1)
        self.assertIsNone(rows[0]["amount"])
        for amount in (None, float("nan"), -1):
            with self.subTest(amount=amount):
                rows, quality = mh.validate_completed_bars([row("10:00", amount=amount)], "sh600000", "30m", "2026-09-28 17:00")
                self.assertFalse(rows)

    def test_hk_aggregation_stays_inside_sessions_and_marks_short_morning_end(self):
        rows, _ = mh.validate_completed_bars([row(t, amount=None) for t in sorted(mh.HK_30_ENDS)],
                                              "hk01810", "30m", "2026-09-28 17:00", amount_optional=True)
        bars, missing = mh.aggregate_hk_60m(rows)
        self.assertEqual([bar["date"][11:] for bar in bars], ["10:30", "11:30", "12:00", "14:00", "15:00", "16:00"])
        self.assertEqual([bar["duration_minutes"] for bar in bars], [60, 60, 30, 60, 60, 60])
        self.assertEqual([bar["volume"] for bar in bars], [200, 200, 100, 200, 200, 200])
        self.assertEqual(bars[3]["component_ends"], ["2026-09-28 13:30", "2026-09-28 14:00"])
        self.assertTrue(bars[2]["partial_session_bar"])
        self.assertFalse(missing)

    def test_hk_incomplete_hour_never_uses_unclosed_component(self):
        rows, _ = mh.validate_completed_bars([row(t) for t in sorted(mh.HK_30_ENDS)], "hk01810", "30m", "2026-09-28 13:55")
        bars, missing = mh.aggregate_hk_60m(rows)
        self.assertEqual(bars[-1]["date"], "2026-09-28 12:00")
        self.assertEqual(missing[0]["date"], "2026-09-28 14:00")

    def test_sina_fallback_keeps_raw_adjustment_and_exact_request_provenance(self):
        session = Session([requests.ConnectionError("public endpoint unavailable"), sina_rows()])
        bars, metadata = mh.fetch_minute_history("sh600000", "30m", session=session, asof="2026-09-28 10:45")
        self.assertEqual([r["date"] for r in bars], ["2026-09-28 10:00", "2026-09-28 10:30"])
        self.assertEqual(metadata["provider"], "Sina")
        self.assertEqual(metadata["adjustment"], "none")
        self.assertEqual(metadata["volume_unit"], "shares")
        self.assertEqual(metadata["source_timestamp_semantics"], "bar_end")
        self.assertEqual(metadata["request_params"]["datalen"], "1970")
        self.assertEqual(metadata["raw_sha256"], hashlib.sha256(metadata["raw_response_text"].encode("utf-8")).hexdigest())
        self.assertEqual(len(metadata["provider_attempts"]), 1)
        self.assertTrue(all(r.closed for r in session.responses))
        self.assertFalse(session.closed)
        json.dumps(metadata)

    def test_eastmoney_keeps_forward_adjustment_declaration(self):
        payload = {"rc": 0, "data": {"klines": ["2026-09-28 10:30,10,10,11,9,1,1000,0,0,0,0"]}}
        session = Session([payload])
        bars, metadata = mh.fetch_minute_history("sh600000", "60m", session=session, asof="2026-09-28 11:00")
        self.assertEqual(metadata["adjustment"], "qfq")
        self.assertEqual(metadata["volume_unit"], "provider_native")
        self.assertEqual(session.calls[0][1]["params"]["klt"], "60")
        self.assertEqual(bars[0]["volume"], 1)

    def test_five_minute_a_share_uses_raw_sina_and_excludes_open_tail(self):
        payload = [{"day":"2026-09-28 "+stamp+":00", "open":"10", "high":"11", "low":"9",
                    "close":"10", "volume":"100", "amount":"1000"}
                   for stamp in ("09:35","09:40","09:45","09:50")]
        session = Session([payload])
        bars, metadata = mh.fetch_minute_history('sh688256','5m',session=session,asof='2026-09-28 09:46')
        self.assertEqual([b['date'][11:] for b in bars],['09:35','09:40','09:45'])
        self.assertEqual(metadata['provider'],'Sina')
        self.assertEqual(metadata['adjustment'],'none')
        self.assertEqual(session.calls[0][1]['params']['scale'],'5')
        self.assertEqual(len(session.calls),1)

    def test_five_minute_hk_end_labels_and_declared_delay(self):
        payload = yahoo_rows(['09:30','09:35','09:55'])
        payload['chart']['result'][0]['meta']['dataGranularity']='5m'
        session=Session([payload])
        bars,metadata=mh.fetch_minute_history('hk01810','5m',session=session,asof='2026-09-28 10:05')
        self.assertEqual([b['date'][11:] for b in bars],['09:35','09:40'])
        self.assertEqual(session.calls[0][1]['params']['range'],'1mo')
        self.assertEqual(metadata['completed_asof'],'2026-09-28T09:50:00+08:00')
        self.assertTrue(all(b['amount'] is None for b in bars))

    def test_json_null_primary_response_still_uses_declared_fallback(self):
        session = Session([None, sina_rows()])
        bars, metadata = mh.fetch_minute_history("sh600000", session=session, asof="2026-09-28 17:00")
        self.assertEqual(len(bars), 3)
        self.assertEqual(metadata["provider"], "Sina")
        self.assertIn("non-object", metadata["provider_attempts"][0]["error"])

    def test_yahoo_start_to_end_excludes_lunch_and_cas_without_fabricating_amount(self):
        stamps = ["09:30", "10:00", "10:30", "11:00", "11:30", "12:00", "12:30", "13:00", "13:30", "14:00", "14:30", "15:00", "15:30", "16:00"]
        session = Session([requests.ConnectionError("offline"), yahoo_rows(stamps)])
        bars, metadata = mh.fetch_minute_history("hk01810", "30m", session=session, asof="2026-09-28 17:00")
        self.assertEqual(len(bars), 11)
        self.assertEqual((bars[0]["date"], bars[-1]["date"]), ("2026-09-28 10:00", "2026-09-28 16:00"))
        self.assertTrue(all(bar["amount"] is None for bar in bars))
        self.assertEqual(len(metadata["excluded_provider_points"]), 3)
        self.assertEqual(metadata["source_timestamp_semantics"], "bar_start")
        self.assertEqual(metadata["timestamp_semantics"], "bar_end")
        self.assertEqual(metadata["adjustment"], "none")

    def test_delayed_hk_live_tail_and_session_aggregation(self):
        session = Session([requests.ConnectionError("offline"), yahoo_rows(["09:30", "10:00", "10:30", "11:00", "11:30", "13:00", "13:30"])])
        bars, metadata = mh.fetch_minute_history("hk01810", "60m", session=session, asof="2026-09-28 13:55")
        self.assertEqual([bar["date"][11:] for bar in bars], ["10:30", "11:30", "12:00"])
        self.assertEqual(metadata["completed_asof"], "2026-09-28T13:40:00+08:00")
        self.assertEqual(session.calls[-1][1]["params"]["interval"], "30m")
        self.assertTrue(metadata["quality"]["incomplete_60m_groups_excluded"])

    def test_transport_backoff_avoids_repeat_failed_primary_for_next_symbol(self):
        session = Session([requests.ConnectionError("offline"), sina_rows(), sina_rows()])
        mh.fetch_minute_history("sh600000", session=session, asof="2026-09-28 17:00")
        _, metadata = mh.fetch_minute_history("sz000001", session=session, asof="2026-09-28 17:00")
        self.assertEqual(len(session.calls), 3)
        self.assertEqual(metadata["provider_attempts"][0]["status"], "temporary_backoff")

    def test_all_failed_retains_errors_and_never_returns_daily_data(self):
        session = Session([requests.ConnectionError("first"), requests.ConnectionError("second")])
        with self.assertRaises(mh.MinuteHistoryError) as caught:
            mh.fetch_minute_history("sh600000", session=session)
        self.assertEqual(len(caught.exception.attempts), 2)
        self.assertFalse(session.closed)

    def test_private_session_is_closed_on_failure(self):
        session = Session([requests.ConnectionError("first"), requests.ConnectionError("second")])
        with patch.object(mh.requests, "Session", return_value=session), self.assertRaises(mh.MinuteHistoryError):
            mh.fetch_minute_history("sh600000")
        self.assertTrue(session.closed)


if __name__ == "__main__":
    unittest.main()
