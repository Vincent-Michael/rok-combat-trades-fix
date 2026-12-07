import json
import unittest
from combat_source import parse_page_snapshot


class ReportingWindowTests(unittest.TestCase):
    def html(self, include_30=True):
        def summary(gained):
            return dict(battles=500, uniqueGovernors=300, killPointsGained=gained,
                        killPointsLost=100, weightedTradePercent=gained,
                        dps=1, sps=2, tps=3, hps=4)
        ranges = {"7d": {"scenarios": {"openField": {"summary": summary(110)}}}}
        if include_30:
            ranges["1m"] = {"scenarios": {"openField": {"summary": summary(130)}}}
        data = dict(generatedAtMs=1800000000000, pairing=dict(primaryCommanderId=10, secondaryCommanderId=621), ranges=ranges)
        flight = [1, "a:" + json.dumps(data) + "\n"]
        return "<script>self.__next_f.push(" + json.dumps(flight) + ")</script>"

    def test_exact_windows(self):
        self.assertEqual(parse_page_snapshot(self.html(), 10, 621)["tradePercent"], 110)
        snapshot = parse_page_snapshot(self.html(), 10, 621, "30d")
        self.assertEqual(snapshot["tradePercent"], 130)
        self.assertEqual(snapshot["sourceRange"], "1m")
        self.assertEqual(parse_page_snapshot(self.html(), 10, 621, "1m")["tradePercent"], 130)

    def test_never_fallback_to_7d(self):
        with self.assertRaises(ValueError):
            parse_page_snapshot(self.html(False), 10, 621, "30d")

    def test_wrong_direction(self):
        with self.assertRaises(ValueError):
            parse_page_snapshot(self.html(), 621, 10, "30d")
