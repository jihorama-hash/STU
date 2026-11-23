"""Write post-unblinding precision scenarios, GT-miss candidates and location clusters."""
from __future__ import annotations

import csv
import argparse
import json
import math
import shutil
from collections import Counter, defaultdict
from pathlib import Path

import cv2

ROOT = Path(__file__).resolve().parents[2]
REVIEWED = ROOT / "outputs/task009/d4_blind_review_20261112/reviewed"
KEY_PATH = ROOT / "outputs/task009/d4_blind_review_20261112_model_key.csv"
SCORE_DIRS = {
    "baseline": ROOT / "outputs/task009/r01_score_baseline_v2_20261112",
    "best": ROOT / "outputs/task009/r01_score_best_v2_20261112",
}
RAW_ROADWAY_MASK = ROOT / "data/calibration/by_video/DJI_0482_roadway_mask.png"
TRAINING_SCOPE_RADIUS = 200
CLUSTER_EPSILON_PX = 80.0
CLUSTER_OUTPUT = REVIEWED / "location_clusters"
CANDIDATE_OUTPUT = REVIEWED / "r01_gt_missing_candidates.csv"
SCENARIO_OUTPUT = REVIEWED / "precision_scenarios.json"


def read_csv(path: Path) -> list[dict[str, str]]:
    with path.open(encoding="utf-8-sig", newline="") as stream:
        return list(csv.DictReader(stream))


def write_csv(path: Path, fields: list[str], rows: list[dict[str, object]]) -> None:
    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields, extrasaction="ignore")
        writer.writeheader(); writer.writerows(rows)


def source_scope_masks():
    road = cv2.imread(str(RAW_ROADWAY_MASK), cv2.IMREAD_GRAYSCALE)
    if road is None:
        raise FileNotFoundError(RAW_ROADWAY_MASK)
    raw = road > 0
    kernel = cv2.getStructuringElement(
        cv2.MORPH_ELLIPSE,
        (TRAINING_SCOPE_RADIUS * 2 + 1, TRAINING_SCOPE_RADIUS * 2 + 1),
    )
    expanded = cv2.dilate(raw.astype("uint8") * 255, kernel) > 0
    return raw, expanded


def person_precision(model: str) -> tuple[int, int, float]:
    rows = read_csv(SCORE_DIRS[model] / "pr_metrics.csv")
    row = next(r for r in rows if float(r["confidence"]) == 0.15
               and float(r["iou_threshold"]) == 0.5 and r["class"] == "person")
    return int(row["tp_precision_scope"]), int(row["fp_precision_scope"]), float(row["precision"])


def write_precision_scenarios(review_rows: dict[str, list[dict[str, str]]]) -> dict[str, object]:
    baseline_tp, baseline_fp, baseline_p = person_precision("baseline")
    best_tp, best_fp, best_p = person_precision("best")
    model_counts = {}
    for model, rows in review_rows.items():
        missing_gt = sum(r["manual_review_category"] == "person_gt_missing" for r in rows)
        uncertain = sum(r["manual_review_category"] == "uncertain" for r in rows)
        duplicates = sum(r["category"] == "a_tile_duplicate"
                         and r["included_in_d4_precision_fp"].lower() == "true" for r in rows)
        values = {
            "original": (person_precision(model)[0], person_precision(model)[1]),
            "gt_missing_tp_candidate": (
                person_precision(model)[0] + missing_gt,
                person_precision(model)[1] - missing_gt,
            ),
            "gt_missing_plus_uncertain_upper_bound": (
                person_precision(model)[0] + missing_gt + uncertain,
                person_precision(model)[1] - missing_gt - uncertain,
            ),
            "gt_missing_plus_duplicate_merge": (
                person_precision(model)[0] + missing_gt,
                person_precision(model)[1] - missing_gt - duplicates,
            ),
        }
        model_counts[model] = {
            "tp_base": person_precision(model)[0],
            "fp_base": person_precision(model)[1],
            "confirmed_gt_missing_candidates": missing_gt,
            "uncertain_upper_bound_candidates": uncertain,
            "automatic_tile_duplicate_fp_candidates": duplicates,
            "scenario_counts": {
                key: {"tp": tp, "fp": fp, "precision": tp / (tp + fp)}
                for key, (tp, fp) in values.items()
            },
        }
    baseline_scenarios = model_counts["baseline"]["scenario_counts"]
    for model in ("baseline", "best"):
        current = model_counts[model]["scenario_counts"]
        for key, values in current.items():
            baseline_value = baseline_scenarios[key]["precision"]
            values["delta_vs_baseline_pp"] = (values["precision"] - baseline_value) * 100
            values["d4_lower_bound"] = baseline_value - 0.03
            values["d4_status"] = "pass" if values["precision"] >= baseline_value - 0.03 else "fail"
    rider = {}
    for model in ("baseline", "best"):
        rows = read_csv(SCORE_DIRS[model] / "rider_inside_vehicle.csv")
        rider[model] = int(next(r["rider_inside_vehicle_count"] for r in rows
                                if float(r["confidence"]) == 0.15
                                and float(r["iou_threshold"]) == 0.5
                                and float(r["containment_threshold"]) == 0.5))
    result = {
        "schema_version": "task009_d4_review_precision_scenarios_v1",
        "scope": {"confidence": 0.15, "iou": 0.5, "complete_frames": 56},
        "formulas": {
            "original": "TP/(TP+FP)",
            "gt_missing_tp_candidate": "(TP+GT_missing)/(TP+FP)",
            "upper_bound": "(TP+GT_missing+uncertain)/(TP+FP)",
            "gt_missing_plus_duplicate_merge": "(TP+GT_missing)/(TP+FP-GT_missing-a_duplicates)",
            "d4": "scenario best precision >= same-scenario baseline precision - 3 percentage points",
        },
        "models": model_counts,
        "rider_inside_vehicle_50pct_reported_counts": rider,
        "rider_rule_note": "Existing pr_metrics retain these rider counts in FP; rider_inside_vehicle.csv reports them separately.",
        "primary_result": "Original D-4 precision remains the main result; all other rows are sensitivity scenarios.",
    }
    SCENARIO_OUTPUT.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return result


def write_gt_missing_candidates(review_rows: dict[str, list[dict[str, str]]], raw, expanded) -> int:
    rows_out = []
    for model, rows in review_rows.items():
        for row in rows:
            if row["manual_review_category"] != "person_gt_missing":
                continue
            x1, y1, x2, y2 = (float(row[key]) for key in ("x1", "y1", "x2", "y2"))
            cx, cy = (x1 + x2) / 2, (y1 + y2) / 2
            ix = min(raw.shape[1] - 1, max(0, round(cx)))
            iy = min(raw.shape[0] - 1, max(0, round(cy)))
            rows_out.append({
                "blind_id": row["blind_id"], "model": model,
                "detection_id": row["detection_id"], "frame_index": row["frame_index"],
                "timestamp_seconds": row["timestamp_seconds"],
                "confidence": row["confidence"], "x1": row["x1"], "y1": row["y1"],
                "x2": row["x2"], "y2": row["y2"],
                "center_x": round(cx, 2), "center_y": round(cy, 2),
                "inside_raw_roadway_mask": bool(raw[iy, ix]),
                "inside_D3_200px_expanded_scope_proxy": bool(expanded[iy, ix]),
                "review_status": "candidate_only_GT_unchanged",
            })
    fields = ["blind_id", "model", "detection_id", "frame_index", "timestamp_seconds",
              "confidence", "x1", "y1", "x2", "y2", "center_x", "center_y",
              "inside_raw_roadway_mask", "inside_D3_200px_expanded_scope_proxy", "review_status"]
    write_csv(CANDIDATE_OUTPUT, fields, rows_out)
    return len(rows_out)


def build_clusters(review_rows: dict[str, list[dict[str, str]]]) -> tuple[list[dict[str, object]], list[dict[str, object]]]:
    key = {r["blind_id"]: r for r in read_csv(KEY_PATH)}
    members = []
    for model, rows in review_rows.items():
        for row in rows:
            category = row["manual_review_category"]
            if category not in {"not_person", "rider"}:
                continue
            cx = (float(row["x1"]) + float(row["x2"])) / 2
            cy = (float(row["y1"]) + float(row["y2"])) / 2
            blind_id = row["blind_id"]
            members.append({
                "blind_id": blind_id, "model": model,
                "detection_id": row["detection_id"], "category": category,
                "frame_index": int(row["frame_index"]),
                "timestamp_seconds": float(row["timestamp_seconds"]),
                "confidence": float(row["confidence"]), "center_x": cx, "center_y": cy,
                "crop_path": f"../crops/{blind_id}.jpg",
                "blind_key_frame": int(key[blind_id]["frame_index"]),
            })
    parents = list(range(len(members)))
    def find(index: int) -> int:
        while parents[index] != index:
            parents[index] = parents[parents[index]]
            index = parents[index]
        return index
    for i, first in enumerate(members):
        for j in range(i):
            second = members[j]
            if math.hypot(first["center_x"] - second["center_x"],
                          first["center_y"] - second["center_y"]) <= CLUSTER_EPSILON_PX:
                a, b = find(i), find(j)
                if a != b:
                    parents[a] = b
    components: dict[int, list[dict[str, object]]] = defaultdict(list)
    for index, member in enumerate(members):
        components[find(index)].append(member)
    groups = list(components.values())
    groups.sort(key=lambda group: (-len(group),
                                   sum(float(m["center_y"]) for m in group) / len(group),
                                   sum(float(m["center_x"]) for m in group) / len(group)))
    cluster_rows = []
    member_rows = []
    rep_root = CLUSTER_OUTPUT / "representatives"
    rep_root.mkdir(parents=True)
    for index, group in enumerate(groups, start=1):
        cluster_id = f"L{index:02d}"
        frames = sorted({int(m["frame_index"]) for m in group})
        cx = sum(float(m["center_x"]) for m in group) / len(group)
        cy = sum(float(m["center_y"]) for m in group) / len(group)
        representative = min(group, key=lambda m: (
            math.hypot(float(m["center_x"]) - cx, float(m["center_y"]) - cy),
            -float(m["confidence"]), int(m["frame_index"]), str(m["blind_id"]),
        ))
        crop_source = REVIEWED / ".." / "crops" / f"{representative['blind_id']}.jpg"
        crop_target = rep_root / f"{cluster_id}_blind_{representative['blind_id']}.jpg"
        shutil.copy2(crop_source.resolve(), crop_target)
        model_counts = Counter(str(m["model"]) for m in group)
        category_counts = Counter(str(m["category"]) for m in group)
        cluster_rows.append({
            "cluster_id": cluster_id, "cluster_type_name": "",
            "count": len(group), "distinct_frame_count": len(frames),
            "repeated_across_frames": len(frames) >= 2,
            "frame_min": min(frames), "frame_max": max(frames),
            "baseline_count": model_counts.get("baseline", 0),
            "best_count": model_counts.get("best", 0),
            "not_person_count": category_counts.get("not_person", 0),
            "rider_count": category_counts.get("rider", 0),
            "centroid_x": round(cx, 2), "centroid_y": round(cy, 2),
            "representative_blind_id": representative["blind_id"],
            "representative_frame": representative["frame_index"],
            "representative_model": representative["model"],
            "representative_crop": f"representatives/{crop_target.name}",
        })
        for member in sorted(group, key=lambda m: (int(m["frame_index"]), str(m["model"]), str(m["blind_id"]))):
            member_rows.append({"cluster_id": cluster_id, "cluster_type_name": "", **member})
    write_csv(CLUSTER_OUTPUT / "location_clusters.csv", list(cluster_rows[0]), cluster_rows)
    write_csv(CLUSTER_OUTPUT / "cluster_members.csv", list(member_rows[0]), member_rows)
    return cluster_rows, member_rows


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--finalize-only", action="store_true",
                        help="Write only a missing cluster summary from already-created supplements.")
    args = parser.parse_args()
    cluster_summary_path = CLUSTER_OUTPUT / "summary.json"
    if args.finalize_only:
        if cluster_summary_path.exists():
            raise FileExistsError(f"Refusing to overwrite cluster summary: {cluster_summary_path}")
        cluster_rows = read_csv(CLUSTER_OUTPUT / "location_clusters.csv")
        member_rows = read_csv(CLUSTER_OUTPUT / "cluster_members.csv")
        precision = json.loads(SCENARIO_OUTPUT.read_text(encoding="utf-8"))
        repeated = [row for row in cluster_rows if row["repeated_across_frames"].lower() == "true"]
        candidate_count = len(read_csv(CANDIDATE_OUTPUT))
        summary = {
            "location_clustering": {
                "method": "connected components of detection-box centers, Euclidean distance threshold",
                "epsilon_px": CLUSTER_EPSILON_PX,
                "scope": "manual categories not_person and rider, combined across models",
                "total_members": len(member_rows), "total_location_clusters": len(cluster_rows),
                "clusters_repeated_in_multiple_frames": len(repeated),
                "members_in_repeated_clusters": sum(int(row["count"]) for row in repeated),
                "spatial_scope_note": "D3 expanded roadway mask is a spatial proxy; canonical GT v2 in_scope is an object/visibility flag.",
            },
            "gt_missing_candidate_count": candidate_count,
            "precision_scenarios_path": SCENARIO_OUTPUT.relative_to(ROOT).as_posix(),
            "candidate_path": CANDIDATE_OUTPUT.relative_to(ROOT).as_posix(),
            "cluster_paths": {
                "clusters": (CLUSTER_OUTPUT / "location_clusters.csv").relative_to(ROOT).as_posix(),
                "members": (CLUSTER_OUTPUT / "cluster_members.csv").relative_to(ROOT).as_posix(),
                "representatives": (CLUSTER_OUTPUT / "representatives").relative_to(ROOT).as_posix(),
            },
            "scenario_manual_counts": {
                model: {key: values[key] for key in (
                    "confirmed_gt_missing_candidates", "uncertain_upper_bound_candidates",
                    "automatic_tile_duplicate_fp_candidates",
                )}
                for model, values in precision["models"].items()
            },
        }
        cluster_summary_path.write_text(
            json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        return
    for path in (SCENARIO_OUTPUT, CANDIDATE_OUTPUT, CLUSTER_OUTPUT):
        if path.exists():
            raise FileExistsError(f"Refusing to overwrite reviewed supplement: {path}")
    CLUSTER_OUTPUT.mkdir(parents=True)
    review_rows = {
        model: read_csv(REVIEWED / model / "audit_reviewed.csv")
        for model in ("baseline", "best")
    }
    precision = write_precision_scenarios(review_rows)
    raw, expanded = source_scope_masks()
    candidate_count = write_gt_missing_candidates(review_rows, raw, expanded)
    clusters, members = build_clusters(review_rows)
    repeated = [row for row in clusters if row["repeated_across_frames"]]
    summary = {
        "location_clustering": {
            "method": "connected components of detection-box centers, Euclidean distance threshold",
            "epsilon_px": CLUSTER_EPSILON_PX,
            "scope": "manual categories not_person and rider, combined across models",
            "total_members": len(members), "total_location_clusters": len(clusters),
            "clusters_repeated_in_multiple_frames": len(repeated),
            "members_in_repeated_clusters": sum(int(r["count"]) for r in repeated),
            "spatial_scope_note": "D3 expanded roadway mask is a spatial proxy; canonical GT v2 in_scope is an object/visibility flag.",
        },
        "gt_missing_candidate_count": candidate_count,
        "precision_scenarios_path": SCENARIO_OUTPUT.relative_to(ROOT).as_posix(),
        "candidate_path": CANDIDATE_OUTPUT.relative_to(ROOT).as_posix(),
        "cluster_paths": {
            "clusters": (CLUSTER_OUTPUT / "location_clusters.csv").relative_to(ROOT).as_posix(),
            "members": (CLUSTER_OUTPUT / "cluster_members.csv").relative_to(ROOT).as_posix(),
            "representatives": (CLUSTER_OUTPUT / "representatives").relative_to(ROOT).as_posix(),
        },
        "scenario_counts": {
            model: {key: values[key] for key in (
                "confirmed_gt_missing_candidates", "uncertain_upper_bound_candidates",
                "automatic_tile_duplicate_fp_candidates",
            )}
            for model, values in precision["models"].items()
        },
    }
    cluster_summary_path.write_text(
        json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
