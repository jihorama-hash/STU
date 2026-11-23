"""Apply a user's blinded D-4 sheet responses without overwriting source audits."""
from __future__ import annotations

import argparse
import csv
import json
import re
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BLIND_ROOT = ROOT / "outputs/task009/d4_blind_review_20261112"
MODEL_KEY = ROOT / "outputs/task009/d4_blind_review_20261112_model_key.csv"
SOURCE_AUDIT_ROOT = ROOT / "outputs/task009/d4_unmatched_audit_20261112"
SCORES = {
    "baseline": ROOT / "outputs/task009/r01_score_baseline_v2_20261112",
    "best": ROOT / "outputs/task009/r01_score_best_v2_20261112",
}
CATEGORIES = {
    "탑승자": "rider",
    "사람 아님": "not_person",
    "판단 불가": "uncertain",
}
HEADER_RE = re.compile(r"^(?:시트|sheet)\s*0?(\d+)\s*$", re.IGNORECASE)
CATEGORY_RE = re.compile(r"^(탑승자|사람 아님|판단 불가)\s*[:：]\s*(.*)$")
ID_RE = re.compile(r"(?<!\d)(\d{3})(?!\d)")


def read_csv(path: Path) -> list[dict[str, str]]:
    with path.open(encoding="utf-8-sig", newline="") as stream:
        return list(csv.DictReader(stream))


def parse_responses(path: Path, index_rows: list[dict[str, str]]) -> dict[str, str]:
    expected_sheet_ids: dict[int, set[str]] = {}
    for row in index_rows:
        expected_sheet_ids.setdefault(int(row["sheet"]), set()).add(row["blind_id"])
    responses: dict[str, str] = {}
    seen_sheets: set[int] = set()
    current_sheet: int | None = None
    for line_number, raw in enumerate(path.read_text(encoding="utf-8-sig").splitlines(), start=1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        header = HEADER_RE.match(line)
        if header:
            current_sheet = int(header.group(1))
            if current_sheet not in expected_sheet_ids or current_sheet in seen_sheets:
                raise ValueError(f"Line {line_number}: unknown or repeated sheet {current_sheet}")
            seen_sheets.add(current_sheet)
            continue
        category = CATEGORY_RE.match(line)
        if not category or current_sheet is None:
            raise ValueError(f"Line {line_number}: expected a sheet header or category line")
        label = CATEGORIES[category.group(1)]
        remainder = category.group(2)
        ids = ID_RE.findall(remainder)
        stripped = ID_RE.sub("", remainder)
        if stripped.strip(" ,;\t"):
            raise ValueError(f"Line {line_number}: enter only 3-digit blind IDs")
        for blind_id in ids:
            if blind_id not in expected_sheet_ids[current_sheet]:
                raise ValueError(f"Line {line_number}: ID {blind_id} is not on sheet {current_sheet:02d}")
            if blind_id in responses:
                raise ValueError(f"Line {line_number}: duplicate response for {blind_id}")
            responses[blind_id] = label
    missing_sheets = sorted(set(expected_sheet_ids) - seen_sheets)
    if missing_sheets:
        raise ValueError(f"Missing sheet headings: {missing_sheets}")
    # The user's protocol defines every unlisted item as a pedestrian GT-miss candidate.
    return {blind_id: responses.get(blind_id, "person_gt_missing")
            for rows in expected_sheet_ids.values() for blind_id in rows}


def pr_values(model: str) -> dict[str, float | int]:
    rows = read_csv(SCORES[model] / "pr_metrics.csv")
    row = next(r for r in rows if float(r["confidence"]) == 0.15
               and float(r["iou_threshold"]) == 0.5 and r["class"] == "person")
    return {"tp": int(row["tp_precision_scope"]), "fp": int(row["fp_precision_scope"]),
            "precision": float(row["precision"])}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--responses", type=Path, required=True,
                        help="User-filled responses.txt in the blind review directory")
    args = parser.parse_args()
    index_rows = read_csv(BLIND_ROOT / "review_index.csv")
    labels = parse_responses(args.responses, index_rows)
    key_rows = read_csv(MODEL_KEY)
    if {row["blind_id"] for row in key_rows} != set(labels):
        raise ValueError("Blind index and separate model key do not contain the same IDs")
    key = {row["blind_id"]: row for row in key_rows}
    output_root = BLIND_ROOT / "reviewed"
    if output_root.exists():
        raise FileExistsError(f"Refusing to overwrite reviewed audit files: {output_root}")
    output_root.mkdir(parents=True)

    by_model_id = {
        (row["model"], row["source_detection_id"]): row["blind_id"] for row in key_rows
    }
    summaries = {}
    for model in ("baseline", "best"):
        source = SOURCE_AUDIT_ROOT / model / "audit.csv"
        rows = read_csv(source)
        fields = list(rows[0])
        for extra in ("blind_id", "manual_review_category", "review_rider"):
            if extra not in fields:
                fields.append(extra)
        model_decisions = {}
        for row in rows:
            row["blind_id"] = ""
            row["manual_review_category"] = ""
            row["review_rider"] = ""
            for field in ("review_person_gt_missing", "review_not_person", "review_uncertain"):
                row[field] = ""
            blind_id = by_model_id.get((model, row["detection_id"]))
            if blind_id is None:
                continue
            category = labels[blind_id]
            row["blind_id"] = blind_id
            row["manual_review_category"] = category
            row["review_person_gt_missing"] = str(category == "person_gt_missing").lower()
            row["review_not_person"] = str(category == "not_person").lower()
            row["review_uncertain"] = str(category == "uncertain").lower()
            row["review_rider"] = str(category == "rider").lower()
            model_decisions[blind_id] = category

        model_dir = output_root / model
        model_dir.mkdir()
        with (model_dir / "audit_reviewed.csv").open("w", encoding="utf-8", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=fields, extrasaction="ignore")
            writer.writeheader(); writer.writerows(rows)

        values = pr_values(model)
        missing_gt = sum(value == "person_gt_missing" for value in model_decisions.values())
        not_person = sum(value == "not_person" for value in model_decisions.values())
        rider = sum(value == "rider" for value in model_decisions.values())
        uncertain = sum(value == "uncertain" for value in model_decisions.values())
        duplicate_count = sum(row["category"] == "a_tile_duplicate"
                              and row["included_in_d4_precision_fp"].lower() == "true"
                              for row in rows)
        tp, fp = int(values["tp"]), int(values["fp"])
        rider_rows = read_csv(SCORES[model] / "rider_inside_vehicle.csv")
        rider_eval_count = int(next(r["rider_inside_vehicle_count"] for r in rider_rows
                                    if float(r["confidence"]) == 0.15
                                    and float(r["iou_threshold"]) == 0.5
                                    and float(r["containment_threshold"]) == 0.5))
        summaries[model] = {
            "original_precision": values["precision"],
            "original_tp": tp, "original_fp": fp,
            "manual_counts_in_d_visual_review": {
                "pedestrian_gt_missing_candidates": missing_gt,
                "not_person": not_person, "rider": rider, "uncertain": uncertain,
            },
            "precision_if_confirmed_gt_missing_are_tp_candidates": (tp + missing_gt) / (tp + fp),
            "tile_duplicate_merge_scenario": {
                "assumed_removed_fp_duplicates": duplicate_count,
                "precision": tp / (tp + fp - duplicate_count),
            },
            "rider_inside_vehicle_count_in_existing_evaluation": rider_eval_count,
            "reviewed_rows": len(model_decisions),
        }

    (output_root / "review_summary.json").write_text(
        json.dumps({
            "schema_version": "task009_d4_blind_review_results_v1",
            "response_file": args.responses.resolve().as_posix(),
            "omitted_ids_are": "person_gt_missing candidate",
            "precision_scope": "confidence 0.15, IoU 0.5, 56 complete frames",
            "original_precision_remains_primary": True,
            "tile_merge_scenario_assumption": "remove all automatically categorized a_tile_duplicate FP; leave TP unchanged",
            "models": summaries,
        }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(json.dumps({"output_root": str(output_root), "models": summaries},
                     ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
