"""Regression coverage for the newly monitored directed commander pairs."""
import unittest
from monitor_inf import PAIRS as INF
from monitor_cav import PAIRS as CAV
from monitor_archer import PAIRS as ARCH
from monitor_30d import GROUPS
from scripts.should_collect import EXPECTED_COUNTS


class PairCoverageTests(unittest.TestCase):
    def test_directed_pairs_and_counts(self):
        required = {
            "inf": {(595, 623), (621, 623), (545, 623)},
            "cav": {(575, 623), (619, 623), (540, 623), (620, 623), (103, 623)},
            "archer": {(624, 611), (611, 624), (624, 623), (624, 179), (624, 6), (509, 624), (187, 624), (624, 187)},
        }
        for group, pairs in (("inf", INF), ("cav", CAV), ("archer", ARCH)):
            ids = {(p, s) for _, p, s in pairs}
            self.assertTrue(required[group] <= ids)
            self.assertEqual(len(ids), len(pairs))
            self.assertEqual(len(pairs), EXPECTED_COUNTS[group])
            self.assertEqual(GROUPS[group], pairs)
