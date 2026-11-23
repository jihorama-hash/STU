"""Summarize completed before-video detection/tracking runs."""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import subprocess
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from statistics import fmean

from roundabout.paths import display_project_path, resolve_project_path


CLIP_IDS = tuple(f"DJI_{number:04d}" for number in range(481, 489))
TRACK_FIELDS = (
    "video_id",
    "frame_index",
    "timestamp_seconds",
    "track_id",
    "object_class",
)


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def quantile(values: list[float], probability: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    position = (len(ordered) - 1) * probability
    lower = int(position)
    upper = min(lower + 1, len(ordered) - 1)
    fraction = position - lower
    return ordered[lower] * (1 - fraction) + ordered[upper] * fraction


def collect_track_lengths(path: Path, clip_id: str) -> list[dict[str, object]]:
    grouped: dict[tuple[str, str], list[float]] = defaultdict(list)
    with path.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        missing = set(TRACK_FIELDS) - set(reader.fieldnames or ())
        if missing:
            raise ValueError(f"{path} missing required columns: {sorted(missing)}")
        for row in reader:
            grouped[(row["object_class"], row["track_id"])].append(
                float(row["timestamp_seconds"])
            )
    return [
        {
            "clip_id": clip_id,
            "class_name": class_name,
            "track_id": track_id,
            "observations": len(times),
            "span_seconds": max(times) - min(times),
        }
        for (class_name, track_id), times in grouped.items()
    ]


def distribution_row(
    clip_id: str, class_name: str, records: list[dict[str, object]]
) -> dict[str, object]:
    observations = [float(record["observations"]) for record in records]
    spans = [float(record["span_seconds"]) for record in records]
    output: dict[str, object] = {
        "clip_id": clip_id,
        "class_name": class_name,
        "track_count": len(records),
        "observations_mean": fmean(observations) if observations else None,
    }
    for label, values in (("observations", observations), ("span_seconds", spans)):
        for name, probability in (("min", None), ("p25", 0.25), ("median", 0.5),
                                  ("p75", 0.75), ("p90", 0.9), ("max", None)):
            if not values:
                value = None
            elif name == "min":
                value = min(values)
            elif name == "max":
                value = max(values)
            else:
                value = quantile(values, probability or 0.0)
            output[f"{label}_{name}"] = value
    return output


def write_csv(path: Path, rows: list[dict[str, object]]) -> None:
    if not rows:
        raise ValueError(f"No rows to write: {path}")
    with path.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def completed_attempts(run_root: Path, clip_id: str) -> list[Path]:
    clip_root = run_root / clip_id
    if not clip_root.is_dir():
        return []
    attempts = []
    for candidate in sorted(clip_root.glob("attempt_*")):
        if all(
            (candidate / name).is_file()
            for name in (".complete", "tracks.csv", "summary.json", "meta.json")
        ):
            attempts.append(candidate)
    return attempts


def build_reports(run_root: Path) -> tuple[list[dict[str, object]], list[dict[str, object]], list[Path]]:
    clip_rows: list[dict[str, object]] = []
    all_records: list[dict[str, object]] = []
    source_files: list[Path] = []
    for clip_id in CLIP_IDS:
        attempts = completed_attempts(run_root, clip_id)
        if not attempts:
            clip_rows.append(
                {
                    "clip_id": clip_id,
                    "status": "incomplete_or_missing",
                    "attempt_dir": None,
                    "processed_frames": None,
                    "elapsed_seconds": None,
                    "run_wall_seconds": None,
                    "track_count": None,
                    "track_rows": None,
                    "nms_time_limit_warning_count": None,
                }
            )
            continue
        attempt = attempts[-1]
        summary_path = attempt / "summary.json"
        tracks_path = attempt / "tracks.csv"
        summary = json.loads(summary_path.read_text(encoding="utf-8"))
        if summary.get("completion_state") != "complete":
            raise ValueError(f"Completion marker and summary disagree: {summary_path}")
        source_files.extend(
            (summary_path, tracks_path, attempt / "meta.json", attempt / "console.log")
        )
        records = collect_track_lengths(tracks_path, clip_id)
        all_records.extend(records)
        clip_rows.append(
            {
                "clip_id": clip_id,
                "status": "complete",
                "attempt_dir": display_project_path(attempt),
                "processed_frames": summary.get("processed_frames"),
                "elapsed_seconds": summary.get("elapsed_seconds"),
                "run_wall_seconds": summary.get("run_wall_seconds"),
                "track_count": summary.get("tracks"),
                "track_rows": summary.get("track_rows"),
                "nms_time_limit_warning_count": summary.get(
                    "nms_time_limit_warning_count"
                ),
            }
        )

    class_groups: dict[tuple[str, str], list[dict[str, object]]] = defaultdict(list)
    all_class_groups: dict[str, list[dict[str, object]]] = defaultdict(list)
    for record in all_records:
        class_name = str(record["class_name"])
        class_groups[(str(record["clip_id"]), class_name)].append(record)
        all_class_groups[class_name].append(record)
    length_rows = [
        distribution_row(clip_id, class_name, records)
        for (clip_id, class_name), records in sorted(class_groups.items())
    ]
    length_rows.extend(
        distribution_row("ALL", class_name, records)
        for class_name, records in sorted(all_class_groups.items())
    )
    return clip_rows, length_rows, source_files


def run(args: argparse.Namespace) -> dict[str, object]:
    run_root = resolve_project_path(args.run_root)
    output_dir = resolve_project_path(args.output_dir)
    if output_dir.exists():
        raise FileExistsError(f"Refusing to overwrite report directory: {output_dir}")
    clip_rows, length_rows, source_files = build_reports(run_root)
    output_dir.mkdir(parents=True)
    write_csv(output_dir / "clip_processing_summary.csv", clip_rows)
    if length_rows:
        write_csv(output_dir / "class_track_length_distribution.csv", length_rows)
    else:
        (output_dir / "class_track_length_distribution.csv").write_text(
            "clip_id,class_name,track_count\n", encoding="utf-8"
        )
    root = Path(__file__).resolve().parents[2]
    meta = {
        "schema": "stu_before8_tracking_summary_v1",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "git_head": subprocess.check_output(
            ["git", "rev-parse", "HEAD"], cwd=root, text=True
        ).strip(),
        "script_path": display_project_path(Path(__file__).resolve()),
        "script_sha256": sha256_file(Path(__file__).resolve()),
        "run_root": display_project_path(run_root),
        "source_files": [
            {"path": display_project_path(path), "sha256": sha256_file(path)}
            for path in source_files
        ],
        "track_length_definition": {
            "observations": "number of sampled detections in the track (frame_step=2)",
            "span_seconds": "max(timestamp_seconds) - min(timestamp_seconds)",
            "quantiles": "linear interpolation at p25, median, p75, p90; min/max also reported",
        },
        "nms_warning_source": "per-clip console.log regex: NMS time limit.*exceeded",
    }
    (output_dir / "summary.meta.json").write_text(
        json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return meta


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-root", required=True)
    parser.add_argument("--output-dir", required=True)
    return parser.parse_args()


def main() -> None:
    print(json.dumps(run(parse_args()), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
