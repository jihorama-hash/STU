from __future__ import annotations

import importlib.util
import unittest
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]


def load_compare():
    spec = importlib.util.spec_from_file_location("before_after_compare", ROOT / "scripts/before_after/compare.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class BeforeAfterMetricTests(unittest.TestCase):
    def test_wilson_and_newcombe_intervals(self):
        compare = load_compare()
        low, high = compare.wilson(10, 100)
        self.assertLess(low, 0.1)
        self.assertGreater(high, 0.1)
        lower, upper = compare.newcombe(12, 100, 10, 100)
        self.assertLess(lower, 0.02)
        self.assertGreater(upper, 0.02)

    def test_rate_ratio_exact_interval(self):
        compare = load_compare()
        ratio, lower, upper = compare.exact_rate_ratio(12, 300, 10, 250)
        self.assertAlmostEqual(ratio, 1.0)
        self.assertLess(lower, ratio)
        self.assertGreater(upper, ratio)

    def test_newcombe_requires_positive_denominators(self):
        compare = load_compare()
        self.assertEqual(compare.newcombe(1, 0, 2, 10), (None, None))

    def test_null_exposure_is_invalid(self):
        compare = load_compare()
        self.assertFalse(compare.has_positive_exposure({"conflict_rate_count": 5, "pedestrian_exposure": None},
                                                       "conflict_rate_count"))
        self.assertFalse(compare.has_positive_exposure({"jaywalking_count": 2, "pedestrian_exposure": 0},
                                                       "jaywalking_count"))
        self.assertTrue(compare.has_positive_exposure({"conflict_rate_count": 5, "pedestrian_exposure": 10},
                                                      "conflict_rate_count"))

    def test_pet_ordering_and_folded_angle(self):
        from scripts.diagnostics.task009_pet_dei_v2 import folded_cross_angle, pet_from_occupancy_intervals

        self.assertAlmostEqual(folded_cross_angle(np.array([1.0, 0.0]), np.array([-1.0, 0.0])), 0.0)
        self.assertAlmostEqual(folded_cross_angle(np.array([1.0, 0.0]), np.array([0.0, 1.0])), 90.0)
        pet, overlap, first = pet_from_occupancy_intervals((1.0, 2.0), (2.4, 3.5))
        self.assertAlmostEqual(pet, 0.4)
        self.assertFalse(overlap)
        self.assertEqual(first, "pedestrian")
        pet, overlap, first = pet_from_occupancy_intervals((2.4, 3.5), (1.0, 2.0))
        self.assertAlmostEqual(pet, 0.4)
        self.assertEqual(first, "vehicle")
        self.assertEqual(pet_from_occupancy_intervals((1.0, 2.4), (2.0, 3.1))[:2], (0.0, True))

    def test_null_exposure_is_insufficient_sample(self):
        config = (ROOT / "configs/before_after_v1.yaml").read_text(encoding="utf-8")
        self.assertIn("manual_pedestrian_exposure: null", config)
        supplement = (ROOT / "scripts/diagnostics/task009_pet_dei_v2_supplement.py").read_text(encoding="utf-8")
        self.assertIn('exposure_cfg is None', supplement)
        self.assertIn('"INSUFFICIENT_SAMPLE" if exposure_missing else "OK"', supplement)


if __name__ == "__main__":
    unittest.main()
