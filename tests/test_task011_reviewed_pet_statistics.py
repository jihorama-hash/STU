"""보고 구간의 꼬리 확률과 후/전 방향을 독립적으로 확인한다."""
from __future__ import annotations

from pathlib import Path
import sys
import unittest

from scipy.stats import binom, poisson

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts/before_after'))
sys.path.insert(0, str(ROOT / 'scripts/diagnostics'))
from compare import exact_rate_ratio
from task009_pet_dei_v2_supplement import poisson_exact_interval


class TestReviewedPetStatistics(unittest.TestCase):
    def test_poisson_interval_has_exact_tail_probabilities(self):
        for count, exposure in ((11, 312), (1, 71)):
            with self.subTest(count=count):
                lower, upper = poisson_exact_interval(count, exposure)
                self.assertAlmostEqual(poisson.sf(count - 1, lower * exposure / 100), .025)
                self.assertAlmostEqual(poisson.cdf(count, upper * exposure / 100), .025)

    def test_zero_facility_has_positive_upper_limit(self):
        lower, upper = poisson_exact_interval(0, 92)
        self.assertEqual(lower, 0)
        self.assertGreater(upper, 0)
        self.assertAlmostEqual(poisson.pmf(0, upper * 92 / 100), .025)

    def test_rate_ratio_conditioned_binomial_tails(self):
        point, lower, upper = exact_rate_ratio(1, 71, 11, 312)
        self.assertAlmostEqual(point, 312 / 781)
        lower_p = lower * 71 / (312 + lower * 71)
        upper_p = upper * 71 / (312 + upper * 71)
        self.assertAlmostEqual(binom.sf(0, 12, lower_p), .025)
        self.assertAlmostEqual(binom.cdf(1, 12, upper_p), .025)
        self.assertLess(lower, 1)
        self.assertGreater(upper, 1)

    def test_reverse_ratio_reciprocates_interval(self):
        point, lower, upper = exact_rate_ratio(1, 71, 11, 312)
        reverse, reverse_lower, reverse_upper = exact_rate_ratio(11, 312, 1, 71)
        self.assertAlmostEqual(reverse, 1 / point)
        self.assertAlmostEqual(reverse_lower, 1 / upper)
        self.assertAlmostEqual(reverse_upper, 1 / lower)
