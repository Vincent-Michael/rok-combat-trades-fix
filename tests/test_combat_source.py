"""Regression tests: stale, unchanged, newer and failed Combat Lab responses."""
import io
import json
import time
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

from combat_source import (
    fetch_page_snapshot,
    fetch_snapshot,
    is_fresh,
    parse_page_snapshot,
    parse_drastc_score,
    save_run_status,
    status_label,
)


class FakeResponse:
    status = 200

    def __init__(self, generated_ms):
        self.payload = {"generatedAtMs": generated_ms}

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self, *args):
        return json.dumps(self.payload).encode("utf-8")


def parser(payload, primary, secondary):
    return {"generatedAtMs": payload["generatedAtMs"], "primary": primary, "secondary": secondary,
            "generatedAtUTC": "sample"}


class SourceFetchTests(unittest.TestCase):
    def check(self, values, previous):
        with patch("combat_source.fetch_page_snapshot", side_effect=ValueError("fixture has no HTML")), patch("combat_source.urlopen", side_effect=[
            FakeResponse(v) if isinstance(v, int) else v for v in values
        ]) as mocked, patch("combat_source.time.sleep"):
            result = fetch_snapshot(595, 621, previous, parser)
        return result, mocked.call_count

    def test_large_html_flight_script_is_not_truncated(self):
        # Synthetic fixture reproduces the observed large Qin/Zhuge page.
        # No browser session content or personal data is included.
        summary = {"battles": 200, "uniqueGovernors": 20,
                   "killPointsGained": 1230, "killPointsLost": 1000,
                   "weightedTradePercent": 123.0, "dps": 400, "sps": 57,
                   "tps": 46, "hps": 1}
        data = {"generatedAtMs": 1796000000000,
                "pairing": {"primaryCommanderId": 509, "secondaryCommanderId": 179},
                "ranges": {"7d": {"scenarios": {"openField": {"summary": summary}}}},
                "padding": "x" * (8 * 1024 * 1024)}
        flight = "a:" + json.dumps(["$", "$L2d", None, {"data": data}])
        html = ("<script>self.__next_f.push(" + json.dumps([1, flight]) + ")</script>").encode()
        self.assertGreater(len(html), 8 * 1024 * 1024)
        response = io.BytesIO(html)
        response.status = 200
        with patch("combat_source.urlopen", return_value=response):
            self.assertEqual(fetch_page_snapshot(509, 179)["tradePercent"], 123.0)

    def test_html_limit_raises_explicit_error(self):
        response = io.BytesIO(b"x" * 17)
        response.status = 200
        with patch("combat_source.MAX_HTML_BYTES", 16), patch("combat_source.urlopen", return_value=response):
            with self.assertRaisesRegex(ValueError, "exceeds 16 bytes"):
                fetch_page_snapshot(509, 179)

    def test_nextjs_page_matches_weighted_trade(self):
        summary = {"battles": 1044316, "uniqueGovernors": 4733,
                   "killPointsGained": 18849988023, "killPointsLost": 13507127397,
                   "weightedTradePercent": 139.55586164965524,
                   "dps": 458.42098323560936, "sps": 76.39694681958183,
                   "tps": 54.1651927972214, "hps": 6.171207375831811}
        data = {"generatedAtMs": 1795393831236,
                "pairing": {"primaryCommanderId": 595, "secondaryCommanderId": 621},
                "ranges": {"7d": {"scenarios": {"openField": {"summary": summary}}}}}
        flight = "a:" + json.dumps(["$", "$L2d", None, {"data": data}])
        html = "<script>self.__next_f.push(" + json.dumps([1, flight]) + ")</script>"
        result = parse_page_snapshot(html, 595, 621)
        self.assertEqual(result["battles"], 1044316)
        self.assertEqual(result["tradePercent"], 139.5559)
        self.assertEqual(result["dps"], 458.421)

    def test_independent_legacy_script_without_newline(self):
        summary = {"battles": 200, "uniqueGovernors": 20,
                   "killPointsGained": 1230, "killPointsLost": 1000,
                   "weightedTradePercent": 123.0, "dps": 400, "sps": 57,
                   "tps": 46, "hps": 1}
        data = {"generatedAtMs": 1796000000000,
                "pairing": {"primaryCommanderId": 509, "secondaryCommanderId": 179},
                "ranges": {"7d": {"scenarios": {"openField": {"summary": summary}}}}}
        def script(row):
            return "<script>self.__next_f.push(" + json.dumps([1, row]) + ")</script>"
        html = script("1:" + json.dumps({"foo": "bar"})) + script("a:" + json.dumps(["$", "$L2d", None, {"data": data}]))
        self.assertEqual(parse_page_snapshot(html, 509, 179)["tradePercent"], 123.0)

    def test_split_flight_chunks_nested_data_and_unrelated_rows(self):
        summary = {"battles": 200, "uniqueGovernors": 20,
                   "killPointsGained": 1230, "killPointsLost": 1000,
                   "weightedTradePercent": 123.0, "dps": 400, "sps": 57,
                   "tps": 46, "hps": 1}
        data = {"generatedAtMs": 1796000000000,
                "pairing": {"primaryCommanderId": 509, "secondaryCommanderId": 179},
                "ranges": {"7d": {"scenarios": {"openField": {"summary": "$c"}}}}}
        wrong = dict(data, pairing={"primaryCommanderId": 179, "secondaryCommanderId": 509},
                     generatedAtMs=1796000001000)
        flight = ("1:I[1,2]\n" + "a:" + json.dumps({"nested": [{"data": wrong}, {"data": data}]})
                  + "\nc:" + json.dumps(summary) + "\n")
        chunks = [flight[i:i+37] for i in range(0, len(flight), 37)]
        html = "".join("<script>self.__next_f.push(" + json.dumps([1, chunk]) + ");</script>"
                       for chunk in chunks)
        result = parse_page_snapshot(html, 509, 179)
        self.assertEqual(result["tradePercent"], 123.0)
        self.assertEqual(result["generatedAtMs"], 1796000000000)
        with self.assertRaises(ValueError):
            parse_page_snapshot(html, 509, 6)

    def test_independent_nested_flight_rows_without_newlines(self):
        data = {"generatedAtMs": 1796000000000,
                "pairing": {"primaryCommanderId": 509, "secondaryCommanderId": 179},
                "ranges": {"7d": {"scenarios": {"openField": {"summary": "$c"}}}}}
        summary = {"battles": 200, "uniqueGovernors": 20,
                   "killPointsGained": 1230, "killPointsLost": 1000,
                   "weightedTradePercent": 123.0, "dps": 400, "sps": 57,
                   "tps": 46, "hps": 1}
        def script(row):
            return "<script>self.__next_f.push(" + json.dumps([1, row]) + ");</script>"
        html = script("1:" + json.dumps({"foo": "bar"})) + script("a:" + json.dumps({"nested": {"data": data}})) + script("c:" + json.dumps(summary))
        self.assertEqual(parse_page_snapshot(html, 509, 179)["tradePercent"], 123.0)
        with self.assertRaisesRegex(ValueError, "target=0"):
            parse_page_snapshot(html, 509, 6)

    def test_drastc_optional_source_score(self):
        html = "<h2>DRASTC</h2><p>Overall score</p><div>7.52<span>/ 10</span></div><p>Confidence</p>"
        self.assertEqual(parse_drastc_score(html), 7.52)
        self.assertEqual(parse_drastc_score(html.replace("7.52", "0")), 0)
        self.assertEqual(parse_drastc_score(html.replace("7.52", "10")), 10)
        self.assertIsNone(parse_drastc_score(html.replace("7.52", "10.1")))
        self.assertIsNone(parse_drastc_score("<script>" + html + "</script>"))
        self.assertIsNone(parse_drastc_score(html + html.replace("7.52", "8.00")))
        self.assertIsNone(parse_drastc_score("<h2>DRASTC</h2><p>Score unavailable</p>"))
        self.assertIsNone(parse_drastc_score("<h2>Other</h2><p>Overall score 7.52 / 10</p>"))

    def test_drastc_same_source_for_both_windows(self):
        summary = {"battles": 200, "uniqueGovernors": 20,
                   "killPointsGained": 1230, "killPointsLost": 1000,
                   "weightedTradePercent": 123.0, "dps": 400, "sps": 57,
                   "tps": 46, "hps": 1}
        window = {"scenarios": {"openField": {"summary": summary}}}
        data = {"generatedAtMs": 1796000000000,
                "pairing": {"primaryCommanderId": 509, "secondaryCommanderId": 179},
                "ranges": {"7d": window, "1m": window}}
        flight = "a:" + json.dumps(["$", "$L2d", None, {"data": data}])
        html = "<script>self.__next_f.push(" + json.dumps([1, flight]) + ")</script>"
        html += "<h2>DRASTC</h2><p>Overall score</p><div>7.52<span>/ 10</span></div>"
        for mode in ("7d", "30d"):
            result = parse_page_snapshot(html, 509, 179, mode)
            self.assertEqual(result["drastcScore"], 7.52)
            self.assertEqual(result["drastcWindow"], "1y/openField")
        with self.assertRaises(ValueError):
            parse_page_snapshot(html, 179, 509)

    def test_html_retry_recovers_without_api(self):
        now = int(time.time() * 1000)
        snapshot = parser({"generatedAtMs": now}, 509, 179)
        with patch("combat_source.fetch_page_snapshot", side_effect=[ValueError("partial HTML"), snapshot]) as page, patch("combat_source.urlopen") as api, patch("combat_source.time.sleep"):
            result = fetch_snapshot(509, 179, now - 1000, parser)
        self.assertEqual(result, (snapshot, "new", None))
        self.assertEqual(page.call_count, 2)
        api.assert_not_called()

    def test_html_access_denied_stops_without_api_request(self):
        forbidden = HTTPError("https://rokbattles.com", 403, "Forbidden", {}, None)
        with patch("combat_source.fetch_page_snapshot", side_effect=forbidden) as page, patch("combat_source.urlopen") as api:
            snapshot, status, error = fetch_snapshot(509, 179, None, parser)
        self.assertIsNone(snapshot)
        self.assertEqual(status, "error")
        self.assertIn("403", error)
        page.assert_called_once()
        api.assert_not_called()

    def test_same_generation_revision_ignores_checked_timestamp(self):
        now = int(time.time() * 1000)
        snapshot = parser({"generatedAtMs": now}, 509, 179)
        previous = dict(snapshot, checkedAtUTC="earlier")
        with patch("combat_source.fetch_page_snapshot", return_value=snapshot):
            self.assertEqual(fetch_snapshot(509, 179, now, parser, previous)[1], "unchanged")
            self.assertEqual(fetch_snapshot(509, 179, now, parser, dict(previous, generatedAtUTC="old"))[1], "revised")

    def test_new_generation_skips_retries_when_fresh(self):
        now = int(time.time() * 1000)
        (data, status, error), attempts = self.check([now], now - 60_000)
        self.assertEqual((status, error, attempts), ("new", None, 1))
        self.assertTrue(is_fresh(data))

    def test_unchanged_is_warning_not_error(self):
        now = int(time.time() * 1000)
        (data, status, error), attempts = self.check([now] * 3, now)
        self.assertEqual((status, error, attempts), ("unchanged", None, 3))
        self.assertIn("UNCHANGED", status_label(status, data))

    def test_stale_site_timestamp_is_not_freshened_by_retrieval(self):
        old = int((time.time() - 9 * 3600) * 1000)
        (data, status, error), attempts = self.check([old] * 3, old)
        self.assertEqual((status, error, attempts), ("unchanged", None, 3))
        self.assertFalse(is_fresh(data))
        self.assertIn("STALE", status_label(status, data))

    def test_retry_accepts_new_generation(self):
        now = int(time.time() * 1000)
        previous = now - 60_000
        (data, status, error), attempts = self.check([previous, now], previous)
        self.assertEqual((status, error, attempts), ("new", None, 2))
        self.assertEqual(data["generatedAtMs"], now)

    def test_regression_does_not_overwrite_stored_snapshot(self):
        now = int(time.time() * 1000)
        (data, status, error), attempts = self.check([now - 120_000] * 3, now)
        self.assertIsNone(data)
        self.assertEqual(status, "error")
        self.assertIn("older than stored", error)

    def test_transport_errors_are_explicit(self):
        (data, status, error), attempts = self.check([OSError("offline")] * 3, None)
        self.assertIsNone(data)
        self.assertEqual(status, "error")
        self.assertIn("offline", error)

    def test_success_and_stale_counts_are_separate(self):
        old = int((time.time() - 9 * 3600) * 1000)
        snapshot = {"generatedAtMs": old, "generatedAtUTC": "old"}
        results = {"595-621": {"ok": True, "status": "unchanged",
                                "error": None, "snapshot": snapshot}}
        store = {}
        save_run_status(store, results)
        self.assertEqual(store["lastRunSuccessCount"], 1)
        self.assertEqual(store["lastRunStaleCount"], 1)
        self.assertEqual(store["lastRunUnchangedCount"], 1)
        self.assertEqual(store["lastRunFreshCount"], 0)
        self.assertEqual(store["lastErrors"], {})
        self.assertIn("595-621", store["lastWarnings"])


if __name__ == "__main__":
    unittest.main()
