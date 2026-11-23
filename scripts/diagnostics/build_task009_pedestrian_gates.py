"""Build per-clip pedestrian count gates from the approved jaywalk ROI polygons."""

from __future__ import annotations

import hashlib
import json
import math
import subprocess
from datetime import datetime, timezone
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
ROI_PATH = ROOT / "data/calibration/jaywalk_roi_2026-11-11.json"
OUTPUT_PATH = ROOT / "data/calibration/pedestrian_gate_lines_2026-11-13.json"
CLIP_IDS = tuple(f"DJI_{n:04d}" for n in range(481, 489))
POLYGON_KEYS = {
    "crosswalk_northwest": "northwest",
    "crosswalk_southwest": "southwest",
    "crosswalk_east": "east",
}


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def midpoint(a: list[float], b: list[float]) -> list[float]:
    return [(float(a[0]) + float(b[0])) / 2, (float(a[1]) + float(b[1])) / 2]


def build() -> dict[str, object]:
    if OUTPUT_PATH.exists() or Path(str(OUTPUT_PATH) + ".meta.json").exists():
        raise FileExistsError(f"Refusing to overwrite pedestrian gate output: {OUTPUT_PATH}")
    source = json.loads(ROI_PATH.read_text(encoding="utf-8"))
    clips: dict[str, object] = {}
    for clip_id in CLIP_IDS:
        clip = source["clips"].get(clip_id)
        if clip is None:
            raise ValueError(f"ROI source has no {clip_id}")
        lines: dict[str, object] = {}
        for polygon_key, direction in POLYGON_KEYS.items():
            points = clip["polygons"][polygon_key]["points"]
            if len(points) != 4:
                raise ValueError(f"{clip_id}/{polygon_key} must have four vertices")
            p1 = midpoint(points[0], points[3])
            p2 = midpoint(points[1], points[2])
            dx, dy = p2[0] - p1[0], p2[1] - p1[1]
            length = math.hypot(dx, dy)
            if length == 0:
                raise ValueError(f"Zero-length pedestrian gate: {clip_id}/{polygon_key}")
            # The direction is intentionally arbitrary: pedestrian volume sums both ways.
            normal = [-dy / length, dx / length]
            lines[f"crosswalk_{direction}"] = {
                "approach": direction,
                "name": {"northwest": "북서 횡단보도", "southwest": "남서 횡단보도", "east": "동측 횡단보도"}[direction],
                "p1": p1,
                "p2": p2,
                "count_direction": normal,
                "source_polygon": polygon_key,
                "source_vertex_rule": "p1=midpoint(P1,P4); p2=midpoint(P2,P3); unbuffered points[0:4]",
            }
        clips[clip_id] = {
            "image_name": clip["image_name"],
            "image_size": clip["image_size"],
            "lines": lines,
        }
    output = {
        "schema": "stu_pedestrian_gate_lines_v1",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "coordinate_system": "source pixel of each clip mid frame (3840x2160)",
        "lines_per_clip": 3,
        "count_rule": "person and bicycle foot-point paths cross each finite centerline; one count per track per line; count plus reverse is pedestrian volume",
        "source_roi": str(ROI_PATH.relative_to(ROOT)),
        "source_roi_sha256": sha256(ROI_PATH),
        "count_direction_note": "arbitrary unit normal; direction is not interpreted for pedestrian volume",
        "clips": clips,
    }
    OUTPUT_PATH.write_text(json.dumps(output, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    code_path = Path(__file__).resolve()
    meta = {
        "schema": "stu_pedestrian_gate_lines_meta_v1",
        "generated_at": output["created_at"],
        "git_head": subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip(),
        "script": str(code_path.relative_to(ROOT)),
        "script_sha256": sha256(code_path),
        "source_roi": str(ROI_PATH.relative_to(ROOT)),
        "source_roi_sha256": output["source_roi_sha256"],
        "output_sha256": sha256(OUTPUT_PATH),
        "coordinate_system": output["coordinate_system"],
        "unit": "source_pixel",
    }
    Path(str(OUTPUT_PATH) + ".meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return {"output": str(OUTPUT_PATH.relative_to(ROOT)), "sha256": meta["output_sha256"],
            "source_roi_sha256": output["source_roi_sha256"], "clips": len(clips)}


if __name__ == "__main__":
    print(json.dumps(build(), ensure_ascii=False, indent=2))
