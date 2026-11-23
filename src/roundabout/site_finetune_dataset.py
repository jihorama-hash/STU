"""Build the TASK-009 tiled YOLO dataset from reviewed training labels."""
from __future__ import annotations

import csv
import hashlib
import json
import random
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import cv2
import numpy as np
import yaml

from roundabout.detect_track import make_slices
from roundabout.site_finetune_labels import (
    CLASS_IDS, assert_frame_allowed, load_frame_whitelist, load_label_file,
    mask_outside_polygon, polygon_from_mask, validate_box_in_polygon,
    validate_label_record,
)

COCO80_NAMES = [
    "person", "bicycle", "car", "motorcycle", "airplane", "bus", "train", "truck",
    "boat", "traffic light", "fire hydrant", "stop sign", "parking meter", "bench",
    "bird", "cat", "dog", "horse", "sheep", "cow", "elephant", "bear", "zebra",
    "giraffe", "backpack", "umbrella", "handbag", "tie", "suitcase", "frisbee",
    "skis", "snowboard", "sports ball", "kite", "baseball bat", "baseball glove",
    "skateboard", "surfboard", "tennis racket", "bottle", "wine glass", "cup", "fork",
    "knife", "spoon", "bowl", "banana", "apple", "sandwich", "orange", "broccoli",
    "carrot", "hot dog", "pizza", "donut", "cake", "chair", "couch", "potted plant",
    "bed", "dining table", "toilet", "tv", "laptop", "mouse", "remote", "keyboard",
    "cell phone", "microwave", "oven", "toaster", "sink", "refrigerator", "book",
    "clock", "vase", "scissors", "teddy bear", "hair drier", "toothbrush",
]
KEPT_CLASS_IDS = set(CLASS_IDS.values())


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def intersect_box(box: dict[str, Any], tile: tuple[int, int, int, int]):
    """Return local xyxy, visible/original area ratio and local center point."""
    tx1, ty1, tx2, ty2 = tile
    x1, y1, x2, y2 = (float(box[k]) for k in ("x1", "y1", "x2", "y2"))
    area = (x2 - x1) * (y2 - y1)
    ix1, iy1 = max(x1, tx1), max(y1, ty1)
    ix2, iy2 = min(x2, tx2), min(y2, ty2)
    if ix2 <= ix1 or iy2 <= iy1 or area <= 0:
        return None
    visible_ratio = (ix2 - ix1) * (iy2 - iy1) / area
    local = (ix1 - tx1, iy1 - ty1, ix2 - tx1, iy2 - ty1)
    center = (int((local[0] + local[2]) / 2), int((local[1] + local[3]) / 2))
    return local, visible_ratio, center


def yolo_xywh(box_xyxy: tuple[float, float, float, float], width: int, height: int):
    x1, y1, x2, y2 = box_xyxy
    return ((x1 + x2) / 2 / width, (y1 + y2) / 2 / height,
            (x2 - x1) / width, (y2 - y1) / height)


def _mask_for_clip(root: Path, clip: str, radius: int) -> np.ndarray:
    mask_id = "DJI_0483_Cut" if clip == "DJI_0483" else clip
    return polygon_from_mask(root / f"data/calibration/by_video/{mask_id}_roadway_mask.png", radius)


def build_dataset(root: Path, output: Path, overlay_dir: Path, *, seed: int = 9009,
                  tile_size: int = 1024, overlap: float = 0.2, radius: int = 200,
                  min_visible_fraction: float = 0.5) -> dict[str, Any]:
    if output.exists() and any(output.iterdir()):
        raise FileExistsError(f"dataset output is not empty: {output}")
    if overlay_dir.exists() and any(overlay_dir.iterdir()):
        raise FileExistsError(f"overlay output is not empty: {overlay_dir}")
    labels_path = root / "data/training_labels/site_finetune_r01_v1/labels.json"
    frame_list_path = root / "data/training_labels/site_finetune_r01_v1/frame_list.csv"
    split_config = root / "configs/site_finetune_r01_v1.yaml"
    labels_payload = load_label_file(labels_path)
    whitelist = load_frame_whitelist(frame_list_path)
    with frame_list_path.open(encoding="utf-8-sig", newline="") as stream:
        frame_rows = list(csv.DictReader(stream))
    output.mkdir(parents=True, exist_ok=True)
    for split in ("train", "val"):
        (output / "images" / split).mkdir(parents=True, exist_ok=True)
        (output / "labels" / split).mkdir(parents=True, exist_ok=True)

    masks: dict[str, np.ndarray] = {}
    stats = {split: {"tiles": 0, "boxes_by_class": Counter(), "clipped_boxes": 0,
                     "dropped_edge_boxes": 0, "ignore_boxes": 0,
                     "polygon_skipped_tiles": 0} for split in ("train", "val")}
    tile_records: list[dict[str, Any]] = []
    overlay_candidates: list[tuple[Path, Path, list[tuple[int, float, float, float, float]]]] = []
    for frame_row in frame_rows:
        clip, frame_index = frame_row["clip_id"], int(frame_row["frame_index"])
        approved = assert_frame_allowed(whitelist, clip, frame_index)
        split = "train" if approved["split"] == "train" else "val"
        frame_key = f"{clip}@{frame_index}"
        frame_record = labels_payload["frames"].get(frame_key)
        if frame_record is None or frame_record.get("reviewed") is not True:
            raise ValueError(f"missing/unreviewed labels: {frame_key}")
        capture = cv2.VideoCapture(str(root / f"data/raw/before/{clip}.MP4"))
        if not capture.isOpened():
            raise OSError(f"could not open video {clip}")
        capture.set(cv2.CAP_PROP_POS_FRAMES, frame_index)
        ok, frame = capture.read()
        capture.release()
        if not ok or frame is None:
            raise OSError(f"could not read approved frame {frame_key}")
        height, width = frame.shape[:2]
        if frame_record.get("width") != width or frame_record.get("height") != height:
            raise ValueError(f"dimension mismatch for {frame_key}")
        if clip not in masks:
            masks[clip] = _mask_for_clip(root, clip, radius)
        mask = masks[clip]
        if mask.shape != (height, width):
            raise ValueError(f"polygon mask dimensions do not match {frame_key}")
        objects = frame_record.get("objects", [])
        for obj in objects:
            validate_label_record(obj, width, height)
            validate_box_in_polygon(obj, mask)
        for tile_index, tile in enumerate(make_slices(width, height, tile_size, tile_size, overlap)):
            x1, y1, x2, y2 = tile
            polygon_tile = mask[y1:y2, x1:x2]
            if not np.any(polygon_tile):
                stats[split]["polygon_skipped_tiles"] += 1
                continue
            tile_w, tile_h = x2 - x1, y2 - y1
            valid: list[dict[str, Any]] = []
            ignored: list[dict[str, Any]] = []
            yolo_rows: list[tuple[int, float, float, float, float]] = []
            for obj in objects:
                clipped = intersect_box(obj, tile)
                if clipped is None:
                    continue
                local, visible_ratio, center = clipped
                local_obj = {"x1": local[0], "y1": local[1], "x2": local[2], "y2": local[3],
                             "ignore": bool(obj["ignore"])}
                if obj["ignore"] or visible_ratio < min_visible_fraction:
                    local_obj["ignore"] = True
                    ignored.append(local_obj)
                    stats[split]["ignore_boxes"] += 1
                    if not obj["ignore"] and visible_ratio < min_visible_fraction:
                        stats[split]["dropped_edge_boxes"] += 1
                    continue
                if polygon_tile[center[1], center[0]] == 0:
                    local_obj["ignore"] = True
                    ignored.append(local_obj)
                    stats[split]["ignore_boxes"] += 1
                    continue
                valid.append(local_obj)
                cls_id = int(obj["class_id"])
                if cls_id not in KEPT_CLASS_IDS:
                    raise ValueError(f"non-retained COCO class id {cls_id}")
                row = (cls_id, *yolo_xywh(local, tile_w, tile_h))
                yolo_rows.append(row)
                if visible_ratio < 1.0:
                    stats[split]["clipped_boxes"] += 1
                stats[split]["boxes_by_class"][str(cls_id)] += 1
            tile_image = frame[y1:y2, x1:x2]
            masked = mask_outside_polygon(tile_image, polygon_tile, ignored + valid, gray=96)
            stem = f"{clip}_{frame_index:06d}_{tile_index:02d}"
            image_path = output / "images" / split / f"{stem}.jpg"
            label_path = output / "labels" / split / f"{stem}.txt"
            if not cv2.imwrite(str(image_path), masked, [cv2.IMWRITE_JPEG_QUALITY, 95]):
                raise OSError(f"could not write {image_path}")
            label_path.write_text("".join(f"{c} {cx:.8f} {cy:.8f} {w:.8f} {h:.8f}\n"
                                          for c, cx, cy, w, h in yolo_rows), encoding="utf-8")
            stats[split]["tiles"] += 1
            tile_records.append({"tile_id": stem, "split": split, "clip_id": clip,
                                 "frame_index": frame_index, "tile_index": tile_index,
                                 "xyxy_source_px": [x1, y1, x2, y2],
                                 "image": str(image_path.relative_to(output)),
                                 "label": str(label_path.relative_to(output)),
                                 "box_count": len(yolo_rows)})
            overlay_candidates.append((image_path, label_path, yolo_rows))

    rng = random.Random(seed)
    selected = rng.sample(overlay_candidates, min(20, len(overlay_candidates)))
    overlay_dir.mkdir(parents=True, exist_ok=True)
    for image_path, label_path, rows in selected:
        image = cv2.imread(str(image_path))
        ih, iw = image.shape[:2]
        for cls_id, cx, cy, bw, bh in rows:
            x1, y1 = int((cx - bw / 2) * iw), int((cy - bh / 2) * ih)
            x2, y2 = int((cx + bw / 2) * iw), int((cy + bh / 2) * ih)
            cv2.rectangle(image, (x1, y1), (x2, y2), (40, 220, 40), 2)
            cv2.putText(image, COCO80_NAMES[cls_id], (x1, max(16, y1 - 4)),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.5, (40, 220, 40), 1, cv2.LINE_AA)
        if not cv2.imwrite(str(overlay_dir / image_path.name), image):
            raise OSError(f"could not write overlay {image_path.name}")

    yaml_data = {"path": str(output.resolve()), "train": "images/train", "val": "images/val",
                 "names": {i: name for i, name in enumerate(COCO80_NAMES)}}
    yaml_path = output / "dataset.yaml"
    yaml_path.write_text(yaml.safe_dump(yaml_data, sort_keys=False, allow_unicode=True), encoding="utf-8")
    stats_out = {s: {**d, "boxes_by_class": dict(sorted(d["boxes_by_class"].items(), key=lambda x: int(x[0])))}
                 for s, d in stats.items()}
    manifest = {
        "schema_version": "task009_tiled_dataset_v1", "task": "TASK-009",
        "created_utc": datetime.now(timezone.utc).isoformat(),
        "inputs": {"labels": "data/training_labels/site_finetune_r01_v1/labels.json",
                   "labels_sha256": sha256(labels_path),
                   "frame_list": "data/training_labels/site_finetune_r01_v1/frame_list.csv",
                   "frame_list_sha256": sha256(frame_list_path),
                   "split_config": "configs/site_finetune_r01_v1.yaml",
                   "split_config_sha256": sha256(split_config)},
        "tiling": {"size_px": tile_size, "overlap": overlap, "polygon_dilation_radius_px": radius,
                   "min_visible_box_fraction": min_visible_fraction,
                   "edge_rule": "retain if clipped area/original area >= threshold; otherwise ignore and gray-mask visible fragment"},
        "class_head": "COCO80; original COCO class indices retained",
        "counts": stats_out, "tile_count": len(tile_records), "tiles": tile_records,
        "overlay_seed": seed, "overlay_count": len(selected),
    }
    manifest_path = output / "manifest.json"
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    meta = {"manifest_sha256": sha256(manifest_path), "dataset_yaml_sha256": sha256(yaml_path),
            "source_labels_sha256": sha256(labels_path), "frame_list_sha256": sha256(frame_list_path),
            "tile_count": len(tile_records), "overlay_dir": str(overlay_dir.relative_to(root))}
    (output / "manifest.meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return manifest
