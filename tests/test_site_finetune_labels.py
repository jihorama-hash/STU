from __future__ import annotations

import csv
import copy
import tempfile
import unittest
from pathlib import Path

import numpy as np

from roundabout.site_finetune_labels import (
    LabelValidationError,
    assert_frame_allowed,
    load_frame_whitelist,
    mask_outside_polygon,
    mark_frame_reviewed,
    merge_boxes,
    next_unique_object_id,
    reassign_duplicate_object_ids,
    suppress_duplicate_drafts,
    validate_box_in_polygon,
    validate_label_record,
)
from roundabout.site_finetune_dataset import intersect_box, yolo_xywh


class SiteFinetuneLabelsTestCase(unittest.TestCase):
    def test_frozen_frame_list_excludes_test_r01_and_boundary_buffers(self) -> None:
        root = Path(__file__).resolve().parents[1]
        whitelist = load_frame_whitelist(
            root / "data/training_labels/site_finetune_r01_v1/frame_list.csv"
        )
        forbidden = [
            ("DJI_0486", 100),
            ("DJI_0482", 3896), ("DJI_0482", 3897), ("DJI_0482", 6293),
            ("DJI_0485", 8417), ("DJI_0485", 8500),
            ("DJI_0487", 0), ("DJI_0487", 299), ("DJI_0487", 8421),
            ("DJI_0488", 0), ("DJI_0488", 299),
        ]
        for clip, frame in forbidden:
            with self.subTest(clip=clip, frame=frame):
                with self.assertRaises(LabelValidationError):
                    assert_frame_allowed(whitelist, clip, frame)

    def test_tile_coordinate_conversion_and_visible_fraction(self) -> None:
        box = {"x1": 900, "y1": 100, "x2": 1100, "y2": 300}
        clipped = intersect_box(box, (1000, 0, 2024, 1024))
        self.assertIsNotNone(clipped)
        local, fraction, center = clipped
        self.assertEqual(local, (0, 100, 100, 300))
        self.assertEqual(fraction, 0.5)
        self.assertEqual(center, (50, 200))
        self.assertEqual(yolo_xywh(local, 1024, 1024), (50 / 1024, 200 / 1024,
                                                          100 / 1024, 200 / 1024))

    def test_duplicate_object_ids_are_reassigned_without_changing_box_data(self) -> None:
        boxes = [
            {"object_id": "DJI_0481_273_10", "x1": 1, "y1": 2, "x2": 9,
             "y2": 12, "class_name": "person", "attributes": ["pm"]},
            {"object_id": "DJI_0481_273_10", "x1": 11, "y1": 12, "x2": 19,
             "y2": 22, "class_name": "car", "attributes": []},
            {"object_id": "DJI_0481_273_09", "x1": 21, "y1": 22, "x2": 29,
             "y2": 32, "class_name": "person", "attributes": []},
            {"object_id": "DJI_0481_273_09", "x1": 31, "y1": 32, "x2": 39,
             "y2": 42, "class_name": "person", "attributes": []},
        ]
        before = copy.deepcopy(boxes)
        changed = reassign_duplicate_object_ids(boxes, "DJI_0481", 273)
        self.assertEqual(changed, 2)
        self.assertEqual(len({box["object_id"] for box in boxes}), len(boxes))
        self.assertEqual([box["object_id"] for box in boxes[:1]],
                         [before[0]["object_id"]])
        self.assertEqual(next_unique_object_id(boxes, "DJI_0481", 273),
                         "DJI_0481_273_13")
        for old, new in zip(before, boxes):
            old.pop("object_id")
            new.pop("object_id")
            self.assertEqual(new, old)

    def test_suppresses_class_agnostic_draft_duplicates_by_confidence(self) -> None:
        boxes = [
            {"object_id": "bicycle", "class_name": "bicycle", "label_source": "model_draft",
             "confidence": 0.4, "x1": 10, "y1": 10, "x2": 110, "y2": 110},
            {"object_id": "car", "class_name": "car", "label_source": "model_draft",
             "confidence": 0.8, "x1": 11, "y1": 11, "x2": 111, "y2": 111},
            {"object_id": "manual", "class_name": "person", "label_source": "manual",
             "confidence": 0.1, "x1": 10, "y1": 10, "x2": 110, "y2": 110},
        ]
        kept, suppressed = suppress_duplicate_drafts(boxes, 0.9)
        self.assertEqual([box["object_id"] for box in kept], ["car", "manual"])
        self.assertEqual([box["object_id"] for box in suppressed], ["bicycle"])

    def test_review_completion_keeps_remaining_drafts_and_records_timestamp(self) -> None:
        draft = {"object_id": "draft", "label_source": "model_draft",
                 "revision_action": "new", "confidence": 0.22}
        already_manual = {"object_id": "manual", "label_source": "manual",
                          "revision_action": "adjusted"}
        frame = {"objects": [draft, already_manual]}
        mark_frame_reviewed(frame, "2026-11-10T09:30:00+09:00")
        self.assertEqual(frame["reviewed"], True)
        self.assertEqual(frame["reviewed_at"], "2026-11-10T09:30:00+09:00")
        self.assertEqual((draft["label_source"], draft["revision_action"]), ("manual", "kept"))
        self.assertEqual((already_manual["label_source"], already_manual["revision_action"]),
                         ("manual", "adjusted"))

    def test_test_and_excluded_frames_cannot_enter_whitelist(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "frames.csv"
            path.write_text(
                "clip_id,frame_index,split\nDJI_0486,100,test\n", encoding="utf-8"
            )
            with self.assertRaises(LabelValidationError):
                load_frame_whitelist(path)

    def test_only_explicit_train_and_validation_frames_are_allowed(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "frames.csv"
            path.write_text(
                "clip_id,frame_index,split\nDJI_0481,10,train\nDJI_0488,20,validation\n",
                encoding="utf-8",
            )
            whitelist = load_frame_whitelist(path)
            self.assertEqual(assert_frame_allowed(whitelist, "DJI_0481", 10)["split"], "train")
            with self.assertRaises(LabelValidationError):
                assert_frame_allowed(whitelist, "DJI_0486", 10)

    def test_outside_polygon_is_gray_but_label_pixels_are_preserved(self) -> None:
        frame = np.full((4, 4, 3), 200, dtype=np.uint8)
        polygon = np.zeros((4, 4), dtype=np.uint8)
        polygon[1:3, 1:3] = 255
        boxes = [{"x1": 0, "y1": 0, "x2": 1, "y2": 1}]
        masked = mask_outside_polygon(frame, polygon, boxes)
        self.assertTrue(np.all(masked[0, 0] == 200))
        self.assertTrue(np.all(masked[0, 1] == 96))
        self.assertTrue(np.all(masked[1, 1] == 200))

    def test_ignore_box_is_gray_and_visible_overlapping_box_is_restored(self) -> None:
        frame = np.full((6, 6, 3), 200, dtype=np.uint8)
        polygon = np.full((6, 6), 255, dtype=np.uint8)
        boxes = [
            {"x1": 1, "y1": 1, "x2": 5, "y2": 5, "ignore": True},
            {"x1": 3, "y1": 3, "x2": 6, "y2": 6, "ignore": False},
        ]
        masked = mask_outside_polygon(frame, polygon, boxes)
        self.assertTrue(np.all(masked[1, 1] == 96))
        self.assertTrue(np.all(masked[3, 3] == 200))

    def test_dropped_edge_fragment_is_gray_but_retained_overlapping_box_stays_visible(self) -> None:
        frame = np.full((8, 8, 3), 210, dtype=np.uint8)
        polygon = np.full((8, 8), 255, dtype=np.uint8)
        # The first box is the visible fragment of an edge box rejected below
        # the 50% retention threshold; the second is a separately retained GT.
        boxes = [
            {"x1": 1, "y1": 1, "x2": 6, "y2": 6, "ignore": True},
            {"x1": 4, "y1": 4, "x2": 8, "y2": 8, "ignore": False},
        ]
        masked = mask_outside_polygon(frame, polygon, boxes, gray=96)
        self.assertTrue(np.all(masked[1:4, 1:4] == 96))
        self.assertTrue(np.all(masked[4:6, 4:6] == 210))
        self.assertTrue(np.all(masked[6:8, 6:8] == 210))

    def test_label_format_checks_bounds_class_and_attributes(self) -> None:
        record = {
            "object_id": "o1", "class_name": "person", "class_id": 0, "x1": 1, "y1": 2,
            "x2": 9, "y2": 12, "ignore": False, "attributes": ["umbrella"],
            "label_source": "manual", "revision_action": "new",
        }
        validate_label_record(record, 20, 20)
        with self.assertRaises(LabelValidationError):
            validate_label_record({**record, "x2": 21}, 20, 20)
        with self.assertRaises(LabelValidationError):
            validate_label_record({**record, "attributes": ["other"]}, 20, 20)

    def test_box_outside_analysis_polygon_is_blocked(self) -> None:
        polygon = np.zeros((20, 20), dtype=np.uint8)
        polygon[5:15, 5:15] = 255
        record = {"x1": 6, "y1": 6, "x2": 10, "y2": 10}
        validate_box_in_polygon(record, polygon)
        with self.assertRaises(LabelValidationError):
            validate_box_in_polygon({"x1": 0, "y1": 0, "x2": 2, "y2": 2}, polygon)

    def test_rider_and_two_wheeler_boxes_merge_into_one_vehicle_box(self) -> None:
        boxes = [
            {"object_id": "p1", "class_name": "person", "class_id": 0, "x1": 2, "y1": 3,
             "x2": 8, "y2": 15, "ignore": False, "attributes": ["pm"],
             "label_source": "model_draft", "revision_action": "new"},
            {"object_id": "m1", "class_name": "motorcycle", "class_id": 3, "x1": 5, "y1": 12,
             "x2": 18, "y2": 25, "ignore": False, "attributes": [],
             "label_source": "model_draft", "revision_action": "new"},
        ]
        merged = merge_boxes(boxes, ["p1", "m1"], "motorcycle")
        self.assertEqual(len(merged), 1)
        self.assertEqual(merged[0]["class_name"], "motorcycle")
        self.assertEqual(merged[0]["class_id"], 3)
        self.assertEqual([merged[0][k] for k in ("x1", "y1", "x2", "y2")], [2, 3, 18, 25])
        self.assertEqual(merged[0]["merged_from"], ["m1", "p1"])


if __name__ == "__main__":
    unittest.main()
