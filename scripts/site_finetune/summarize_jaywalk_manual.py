"""Summarize manually confirmed pedestrian crossing events.

Input CSV schema (one row per completed crossing event):
    clip_id,event_id,event_type,crosswalk_id,location_x_px,location_y_px

``event_type`` is ``jaywalking`` or ``crosswalk``. ``crosswalk_id`` is NW, SW,
E, or NONE; jaywalking rows use the nearest crosswalk or NONE. Coordinates are
the event midpoint in that clip's source pixels (3840x2160).
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import subprocess
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

import cv2
import numpy as np

from roundabout.paths import display_project_path, resolve_project_path


CLIP_IDS = tuple(f"DJI_{number:04d}" for number in range(481, 489))
CROSSWALKS = ("NW", "SW", "E", "NONE")
EVENT_TYPES = ("jaywalking", "crosswalk")
INPUT_FIELDS = (
    "clip_id",
    "event_id",
    "event_type",
    "crosswalk_id",
    "location_x_px",
    "location_y_px",
)


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def read_events(path: Path) -> list[dict[str, object]]:
    events: list[dict[str, object]] = []
    seen: set[tuple[str, str]] = set()
    with path.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        missing = set(INPUT_FIELDS) - set(reader.fieldnames or ())
        if missing:
            raise ValueError(f"Missing required columns: {sorted(missing)}")
        for line_number, row in enumerate(reader, start=2):
            clip_id = (row["clip_id"] or "").strip()
            event_id = (row["event_id"] or "").strip()
            event_type = (row["event_type"] or "").strip().lower()
            crosswalk_id = (row["crosswalk_id"] or "").strip().upper()
            if clip_id not in CLIP_IDS:
                raise ValueError(f"Line {line_number}: unknown clip_id {clip_id!r}")
            if not event_id:
                raise ValueError(f"Line {line_number}: event_id is required")
            if (clip_id, event_id) in seen:
                raise ValueError(f"Line {line_number}: duplicate event_id in {clip_id}")
            if event_type not in EVENT_TYPES:
                raise ValueError(
                    f"Line {line_number}: event_type must be one of {EVENT_TYPES}"
                )
            if crosswalk_id not in CROSSWALKS:
                raise ValueError(
                    f"Line {line_number}: crosswalk_id must be one of {CROSSWALKS}"
                )
            if event_type == "crosswalk" and crosswalk_id == "NONE":
                raise ValueError(
                    f"Line {line_number}: marked-crossing event needs NW, SW, or E"
                )
            try:
                x = float(row["location_x_px"])
                y = float(row["location_y_px"])
            except (TypeError, ValueError) as error:
                raise ValueError(f"Line {line_number}: invalid source-pixel location") from error
            if not (0 <= x < 3840 and 0 <= y < 2160):
                raise ValueError(f"Line {line_number}: location is outside 3840x2160")
            seen.add((clip_id, event_id))
            events.append(
                {
                    "clip_id": clip_id,
                    "event_id": event_id,
                    "event_type": event_type,
                    "crosswalk_id": crosswalk_id,
                    "x": x,
                    "y": y,
                }
            )
    if not events:
        raise ValueError("Input CSV contains no crossing events")
    return events


def ratio(numerator: int, denominator: int) -> float | None:
    return numerator / denominator if denominator else None


def aggregate_events(
    events: list[dict[str, object]],
) -> tuple[list[dict[str, object]], list[dict[str, object]]]:
    by_clip: dict[str, Counter[str]] = defaultdict(Counter)
    by_clip_crosswalk: dict[tuple[str, str], Counter[str]] = defaultdict(Counter)
    totals: Counter[str] = Counter()
    total_crosswalks: dict[str, Counter[str]] = defaultdict(Counter)
    for event in events:
        clip_id = str(event["clip_id"])
        event_type = str(event["event_type"])
        crosswalk_id = str(event["crosswalk_id"])
        by_clip[clip_id][event_type] += 1
        by_clip_crosswalk[(clip_id, crosswalk_id)][event_type] += 1
        totals[event_type] += 1
        total_crosswalks[crosswalk_id][event_type] += 1

    clip_rows: list[dict[str, object]] = []
    for clip_id in CLIP_IDS:
        values = by_clip[clip_id]
        all_events = values["jaywalking"] + values["crosswalk"]
        clip_rows.append(
            {
                "clip_id": clip_id,
                "all_crossing_events": all_events,
                "jaywalking_events": values["jaywalking"],
                "marked_crossing_events": values["crosswalk"],
                "jaywalking_share_pct": (
                    100 * ratio(values["jaywalking"], all_events)
                    if all_events
                    else None
                ),
            }
        )
    total_events = totals["jaywalking"] + totals["crosswalk"]
    clip_rows.append(
        {
            "clip_id": "ALL",
            "all_crossing_events": total_events,
            "jaywalking_events": totals["jaywalking"],
            "marked_crossing_events": totals["crosswalk"],
            "jaywalking_share_pct": (
                100 * ratio(totals["jaywalking"], total_events) if total_events else None
            ),
        }
    )

    crosswalk_rows: list[dict[str, object]] = []
    for clip_id in (*CLIP_IDS, "ALL"):
        clip_jaywalking = (
            totals["jaywalking"] if clip_id == "ALL" else by_clip[clip_id]["jaywalking"]
        )
        for crosswalk_id in CROSSWALKS:
            values = (
                total_crosswalks[crosswalk_id]
                if clip_id == "ALL"
                else by_clip_crosswalk[(clip_id, crosswalk_id)]
            )
            events_here = values["jaywalking"] + values["crosswalk"]
            crosswalk_rows.append(
                {
                    "clip_id": clip_id,
                    "crosswalk_id": crosswalk_id,
                    "jaywalking_events": values["jaywalking"],
                    "marked_crossing_events": values["crosswalk"],
                    "all_crossing_events": events_here,
                    "share_of_clip_jaywalking_pct": (
                        100 * ratio(values["jaywalking"], clip_jaywalking)
                        if clip_jaywalking
                        else None
                    ),
                }
            )
    return clip_rows, crosswalk_rows


def write_location_images(
    events: list[dict[str, object]], roi_path: Path, images_dir: Path, output_dir: Path
) -> list[str]:
    roi_data = json.loads(roi_path.read_text(encoding="utf-8"))
    clips = roi_data["clips"]
    image_names = {
        clip_id: clips[clip_id]["image_name"]
        for clip_id in CLIP_IDS
        if clip_id in clips
    }
    output_images: list[str] = []
    colors = {"jaywalking": (20, 20, 240), "crosswalk": (30, 180, 30)}
    for clip_id in CLIP_IDS:
        clip_events = [event for event in events if event["clip_id"] == clip_id]
        if not clip_events:
            continue
        if clip_id not in image_names:
            raise ValueError(f"ROI file has no reference image for {clip_id}")
        image_path = images_dir / image_names[clip_id]
        image = cv2.imread(str(image_path))
        if image is None:
            raise FileNotFoundError(f"Could not read location-map background: {image_path}")
        for crosswalk_id, key in (
            ("NW", "crosswalk_northwest"),
            ("SW", "crosswalk_southwest"),
            ("E", "crosswalk_east"),
        ):
            polygon = clips[clip_id]["polygons"][key]["points"]
            points = np.asarray(polygon, dtype=np.int32).reshape((-1, 1, 2))
            cv2.polylines(image, [points], True, (255, 180, 0), 5)
            center = np.mean(np.asarray(polygon), axis=0).astype(int)
            cv2.putText(
                image,
                crosswalk_id,
                tuple(center),
                cv2.FONT_HERSHEY_SIMPLEX,
                1.2,
                (255, 255, 255),
                4,
                cv2.LINE_AA,
            )
        for event in clip_events:
            point = (round(float(event["x"])), round(float(event["y"])))
            color = colors[str(event["event_type"])]
            cv2.circle(image, point, 19, color, -1, cv2.LINE_AA)
            cv2.circle(image, point, 23, (255, 255, 255), 3, cv2.LINE_AA)
            cv2.putText(
                image,
                str(event["event_id"]),
                (point[0] + 18, point[1] - 12),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.9,
                (255, 255, 255),
                3,
                cv2.LINE_AA,
            )
        cv2.rectangle(image, (20, 20), (1050, 100), (0, 0, 0), -1)
        cv2.putText(
            image,
            "Red: jaywalking | Green: marked crossing | ROI: NW/SW/E",
            (40, 74),
            cv2.FONT_HERSHEY_SIMPLEX,
            1.0,
            (255, 255, 255),
            2,
            cv2.LINE_AA,
        )
        image_out = output_dir / "locations" / f"{clip_id}_manual_crossings.jpg"
        image_out.parent.mkdir(parents=True, exist_ok=True)
        if not cv2.imwrite(str(image_out), image):
            raise OSError(f"Could not write location map: {image_out}")
        output_images.append(display_project_path(image_out))
    return output_images


def write_csv(path: Path, rows: list[dict[str, object]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if not rows:
        raise ValueError(f"No rows to write: {path}")
    with path.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def run(args: argparse.Namespace) -> dict[str, object]:
    input_path = resolve_project_path(args.input_csv)
    roi_path = resolve_project_path(args.roi_json)
    images_dir = resolve_project_path(args.images_dir)
    output_dir = resolve_project_path(args.output_dir)
    if output_dir.exists():
        raise FileExistsError(f"Refusing to overwrite existing output directory: {output_dir}")
    events = read_events(input_path)
    clip_rows, crosswalk_rows = aggregate_events(events)
    output_dir.mkdir(parents=True)
    write_csv(output_dir / "jaywalking_by_clip.csv", clip_rows)
    write_csv(output_dir / "jaywalking_by_crosswalk.csv", crosswalk_rows)
    location_images = write_location_images(events, roi_path, images_dir, output_dir)
    project_root = Path(__file__).resolve().parents[2]
    meta = {
        "schema": "stu_manual_jaywalk_summary_v1",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "git_head": subprocess.check_output(
            ["git", "rev-parse", "HEAD"], cwd=project_root, text=True
        ).strip(),
        "script_path": display_project_path(Path(__file__).resolve()),
        "script_sha256": sha256_file(Path(__file__).resolve()),
        "input_csv": display_project_path(input_path),
        "input_csv_sha256": sha256_file(input_path),
        "roi_json": display_project_path(roi_path),
        "roi_json_sha256": sha256_file(roi_path),
        "row_count": len(events),
        "input_columns": list(INPUT_FIELDS),
        "ratio_definitions": {
            "clip_jaywalking_share": "jaywalking events / all manually confirmed crossing events in clip",
            "crosswalk_jaywalking_share": "jaywalking events assigned to nearest crosswalk / all jaywalking events in clip",
        },
        "location_coordinate_system": "clip-specific source pixels, 3840x2160",
        "location_images": location_images,
    }
    (output_dir / "summary.meta.json").write_text(
        json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return meta


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input-csv", required=True, help="Manually confirmed event table")
    parser.add_argument(
        "--roi-json", default="data/calibration/jaywalk/jaywalk_roi_2026-11-11.json"
    )
    parser.add_argument("--images-dir", default="outputs/task009/roi_preparation_20261111")
    parser.add_argument(
        "--output-dir", required=True, help="New output directory; existing paths are refused"
    )
    return parser.parse_args()


def main() -> None:
    print(json.dumps(run(parse_args()), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
