from __future__ import annotations

import unittest

import numpy as np

from roundabout.roadway_precision import spatial_person_precision


class RoadwayPrecisionTestCase(unittest.TestCase):
    def test_scope_filter_and_rider_exclusion_follow_matching(self) -> None:
        mask = np.zeros((100, 100), dtype=bool)
        mask[:50, :50] = True
        gt = [
            {"frame_index": 1, "object_class": "person", "foot_x": 10, "foot_y": 10,
             "box": [1, 1, 10, 10]},
            {"frame_index": 1, "object_class": "person", "foot_x": 15, "foot_y": 40,
             "box": [10, 30, 20, 40]},
            {"frame_index": 1, "object_class": "person", "foot_x": 80, "foot_y": 80,
             "box": [70, 70, 90, 90]},
            {"frame_index": 1, "object_class": "motorcycle", "foot_x": 30, "foot_y": 40,
             "box": [20, 20, 40, 40]},
        ]
        detections = [
            {"frame_index": 1, "object_class": "person", "confidence": 0.9,
             "box": [1, 1, 10, 10]},
            {"frame_index": 1, "object_class": "person", "confidence": 0.8,
             "box": [70, 70, 90, 90]},
            {"frame_index": 1, "object_class": "person", "confidence": 0.7,
             "box": [25, 5, 35, 15]},
            {"frame_index": 1, "object_class": "person", "confidence": 0.8,
             "box": [25, 20, 35, 40]},
            {"frame_index": 1, "object_class": "person", "confidence": 0.8,
             "box": [37, 37, 48, 48]},
            {"frame_index": 1, "object_class": "person", "confidence": 0.8,
             "box": [75, 70, 90, 90]},
        ]
        ignores = [{"frame_index": 1, "object_class": "person", "box": [35, 35, 45, 45]}]

        result = spatial_person_precision(
            gt, detections, {1}, 0.15, 0.5, mask, ignores, rider_containment=0.5,
        )

        self.assertEqual(result["tp_in_scope"], 1)
        self.assertEqual(result["fn_in_scope"], 1)
        self.assertEqual(result["out_of_scope_matched_pairs_excluded"], 1)
        self.assertEqual(result["ignored_fp_in_scope"], 1)
        self.assertEqual(result["fp_in_scope_before_rider"], 2)
        self.assertEqual(result["rider_fp_excluded"], 1)
        self.assertEqual(result["fp_in_scope_after_rider"], 1)
        self.assertEqual(result["precision_after_rider"], 0.5)


if __name__ == "__main__":
    unittest.main()
