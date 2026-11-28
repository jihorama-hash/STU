"""무단횡단율 비교의 Wilson 구간과 후−전 차이 방향을 검증한다."""
from __future__ import annotations

from pathlib import Path
import sys
import unittest

from scipy.stats import norm

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts/before_after'))
from compare import newcombe, wilson


class TestJaywalkingComparison(unittest.TestCase):
    def test_wilson_endpoints_invert_score_test(self):
        for count, exposure in ((32, 312), (11, 71), (1, 5)):
            with self.subTest(count=count):
                for endpoint in wilson(count, exposure):
                    z = (count / exposure - endpoint) / (endpoint * (1 - endpoint) / exposure) ** .5
                    self.assertAlmostEqual(abs(z), norm.ppf(.975))

    def test_newcombe_reverses_difference_direction(self):
        lo, hi = newcombe(11, 71, 32, 312)
        rlo, rhi = newcombe(32, 312, 11, 71)
        self.assertAlmostEqual(rlo, -hi)
        self.assertAlmostEqual(rhi, -lo)
        self.assertLess(lo, 0)
        self.assertGreater(hi, 0)

    def test_identical_periods_have_symmetric_difference_interval(self):
        lo, hi = newcombe(32, 312, 32, 312)
        self.assertAlmostEqual(lo, -hi)
        self.assertLess(lo, 0)
        self.assertGreater(hi, 0)

    def test_wilson_zero_and_full_counts(self):
        lo, hi = wilson(0, 5)
        rlo, rhi = wilson(5, 5)
        self.assertAlmostEqual(lo, 0)
        self.assertAlmostEqual(rhi, 1)
        self.assertAlmostEqual(hi, 1 - rlo)
