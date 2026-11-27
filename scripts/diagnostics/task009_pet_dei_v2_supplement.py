"""Add bicycle/motorcycle duplicate exclusions and exposure conflict rates."""

from __future__ import annotations

import csv
import argparse
import hashlib
import json
import math
import sys
from pathlib import Path

from scipy.stats import chi2
import yaml


ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts/before_after"))
from pet_scope import DEFAULT_SCOPE, load_pet_scope
OUTPUT = ROOT / "outputs/task009/final_pipeline/pet_dei_20261113_v2"
EVENTS = OUTPUT / "pet_interactions_v2.csv"
EXCLUDED = OUTPUT / "bicycle_motorcycle_duplicates_excluded.csv"
RATES = OUTPUT / "conflict_rate_by_crosswalk_radius.csv"
REPORT = OUTPUT / "report.md"
PEDESTRIAN_EXPOSURE = {}
RADIUS_VALUES = (32, 64, 96)
DUPLICATE_TIME_MAX = 0.2
CONFLICT_THRESHOLD_S = 1.5
FIELDS = [
    "event_id", "radius_px", "clip_id", "crosswalk", "bicycle_track_id",
    "motorcycle_track_id", "bicycle_path_crossing_seconds",
    "motorcycle_path_crossing_seconds", "path_crossing_time_difference_seconds",
    "bicycle_circle_entry_seconds", "motorcycle_circle_entry_seconds",
    "circle_entry_time_difference_seconds", "bicycle_circle_exit_seconds",
    "motorcycle_circle_exit_seconds", "circle_exit_time_difference_seconds",
    "exclusion_reason",
]


def read_events() -> list[dict[str, str]]:
    with EVENTS.open(encoding="utf-8-sig", newline="") as stream:
        return list(csv.DictReader(stream))


def bicycle_motorcycle_duplicate(row: dict[str, str]) -> dict[str, str] | None:
    first_class, second_class = row["first_class_name"], row["second_class_name"]
    if {first_class, second_class} != {"bicycle", "motorcycle"}:
        return None
    first_prefix = "first" if first_class == "bicycle" else "second"
    second_prefix = "second" if first_prefix == "first" else "first"
    crossing_delta = abs(float(row[f"{first_prefix}_path_intersection_seconds"])
                         - float(row[f"{second_prefix}_path_intersection_seconds"]))
    entry_delta = abs(float(row[f"{first_prefix}_circle_entry_seconds"])
                      - float(row[f"{second_prefix}_circle_entry_seconds"]))
    exit_delta = abs(float(row[f"{first_prefix}_circle_exit_seconds"])
                     - float(row[f"{second_prefix}_circle_exit_seconds"]))
    if not (crossing_delta < DUPLICATE_TIME_MAX and entry_delta < DUPLICATE_TIME_MAX and exit_delta < DUPLICATE_TIME_MAX):
        return None
    return {
        "event_id": row["event_id"],
        "radius_px": row["radius_px"],
        "clip_id": row["clip_id"],
        "crosswalk": row["crosswalk_id"],
        "bicycle_track_id": row[f"{first_prefix}_track_id"],
        "motorcycle_track_id": row[f"{second_prefix}_track_id"],
        "bicycle_path_crossing_seconds": row[f"{first_prefix}_path_intersection_seconds"],
        "motorcycle_path_crossing_seconds": row[f"{second_prefix}_path_intersection_seconds"],
        "path_crossing_time_difference_seconds": f"{crossing_delta:.6f}",
        "bicycle_circle_entry_seconds": row[f"{first_prefix}_circle_entry_seconds"],
        "motorcycle_circle_entry_seconds": row[f"{second_prefix}_circle_entry_seconds"],
        "circle_entry_time_difference_seconds": f"{entry_delta:.6f}",
        "bicycle_circle_exit_seconds": row[f"{first_prefix}_circle_exit_seconds"],
        "motorcycle_circle_exit_seconds": row[f"{second_prefix}_circle_exit_seconds"],
        "circle_exit_time_difference_seconds": f"{exit_delta:.6f}",
        "exclusion_reason": "bicycle_motorcycle_same_object_duplicate (<0.2s for crossing, circle entry, and circle exit)",
    }


def poisson_exact_interval(count: int, exposure: int) -> tuple[float, float]:
    lower_count = 0.0 if count == 0 else 0.5 * float(chi2.ppf(0.025, 2 * count))
    upper_count = 0.5 * float(chi2.ppf(0.975, 2 * (count + 1)))
    return 100 * lower_count / exposure, 100 * upper_count / exposure


def write_csv(path: Path, rows: list[dict[str, object]], fields: list[str]) -> None:
    with path.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def main() -> None:
    global OUTPUT, EVENTS, EXCLUDED, RATES, REPORT, PEDESTRIAN_EXPOSURE, RADIUS_VALUES, DUPLICATE_TIME_MAX, CONFLICT_THRESHOLD_S
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--period", choices=("before", "after"), default="before")
    parser.add_argument("--output-root", default="outputs/task009/final_pipeline/pet_dei_20261113_v2")
    parser.add_argument("--config", default="configs/before_after_v1.yaml")
    parser.add_argument("--roi-config", default=DEFAULT_SCOPE)
    args = parser.parse_args()
    config_path = (ROOT / args.config).resolve()
    config = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    scope_config, period_scope = load_pet_scope(args.roi_config, args.period)
    crosswalks = tuple(period_scope["roi_ids"].values())
    exposure_cfg=period_scope.get("manual_pedestrian_exposure")
    PEDESTRIAN_EXPOSURE = ({str(k): int(v) for k, v in exposure_cfg.items()}
                           if exposure_cfg is not None else {})
    RADIUS_VALUES = tuple(int(v) for v in config["pet"]["radii_px"])
    DUPLICATE_TIME_MAX = float(config["pet"]["bicycle_motorcycle_duplicate"]["time_seconds_max_each"])
    CONFLICT_THRESHOLD_S = float(config["pet"]["conflict_threshold_seconds"])
    OUTPUT = (ROOT / args.output_root).resolve()
    EVENTS = OUTPUT / "pet_interactions_v2.csv"
    EXCLUDED = OUTPUT / "bicycle_motorcycle_duplicates_excluded.csv"
    RATES = OUTPUT / "conflict_rate_by_crosswalk_radius.csv"
    REPORT = OUTPUT / "report.md"
    events = read_events()
    excluded = [item for row in events if (item := bicycle_motorcycle_duplicate(row)) is not None]
    write_csv(EXCLUDED, excluded, FIELDS)
    excluded_ids = {row["event_id"] for row in excluded}
    rate_rows: list[dict[str, object]] = []
    for radius in RADIUS_VALUES:
        for crosswalk in (*crosswalks, "ALL"):
            exposure_missing = exposure_cfg is None or crosswalk != "ALL" and crosswalk not in PEDESTRIAN_EXPOSURE
            exposure = (sum(PEDESTRIAN_EXPOSURE.values()) if crosswalk == "ALL"
                        else PEDESTRIAN_EXPOSURE.get(crosswalk))
            matching = [row for row in events if int(row["radius_px"]) == radius
                        and (crosswalk == "ALL" or row["crosswalk_id"] == crosswalk)]
            pet_near = [row for row in matching if float(row["pet_seconds"]) < CONFLICT_THRESHOLD_S]
            excluded_near = [row for row in pet_near if row["event_id"] in excluded_ids]
            count = len(pet_near) - len(excluded_near)
            lower, upper = (None, None) if exposure_missing else poisson_exact_interval(count, exposure)
            rate_rows.append({
                "radius_px": radius,
                "crosswalk": crosswalk,
                "manual_pedestrian_exposure": None if exposure_missing else exposure,
                "pet_lt_1_5s_count_before_duplicate_exclusion": len(pet_near),
                "bicycle_motorcycle_duplicates_excluded": len(excluded_near),
                "pet_lt_1_5s_count_after_duplicate_exclusion": count,
                "conflict_rate_percent": None if exposure_missing else round(100 * count / exposure, 3),
                "poisson_exact_95_lower_percent": None if exposure_missing else round(lower, 3),
                "poisson_exact_95_upper_percent": None if exposure_missing else round(upper, 3),
                "status": "INSUFFICIENT_SAMPLE" if exposure_missing else "OK",
            })
    fields = list(rate_rows[0])
    write_csv(RATES, rate_rows, fields)

    report = REPORT.read_text(encoding="utf-8")
    section_start = "\n## 이륜차 중복 검출 보정 및 노출 대비 상충률\n"
    if section_start in report:
        report = report.split(section_start, 1)[0]
    exposure_text=("- 수동 분모 미입력. 개선 후 수동 집계가 등록될 때까지 상충률은 `INSUFFICIENT_SAMPLE`이다."
                   if args.period == "after" and not exposure_cfg
                   else f"- 시기별 횡단보도 분모: {PEDESTRIAN_EXPOSURE}; 교차로 전체는 {sum(PEDESTRIAN_EXPOSURE.values())}명이다. 시설별 값은 내역이며 전후 비교 단위는 교차로 전체다.")
    section = [
        section_start.rstrip("\n"),
        "",
        "bicycle–motorcycle 쌍에서 경로 교차 시각 차, 상충원 진입 시각 차, 이탈 시각 차가 모두 각각 0.2초 미만이면 같은 객체의 중복 검출로 판정해 상충률 분자에서 제외했다. 제외 이벤트는 별도 CSV에 남겼다. 중복 제외는 상충률 계산에 적용했으며, 기존 PET 분포·히트맵과 원본 이벤트 CSV는 추적 가능한 원자료로 보존했다.",
        "",
        f"- 전체 반경에서 제외 판정된 이벤트는 {len(excluded)}건이다.",
        "- 노출 대비 상충률 = 중복 제외 후 PET<1.5초 건수 / 수동 횡단 보행자 수 × 100. 포아송 정확(Poisson exact) 95% 구간은 해당 건수의 Garwood 구간을 같은 노출량으로 나누어 계산했다.",
        exposure_text + " 아래 수치는 32/64/96px 모두 포함한다.",
        "",
        "| 반경 | 횡단보도 | 수동 보행자 수 | PET<1.5 원건수 | 중복 제외 | 보정 건수 | 상충률 | 포아송 정확 95% CI |",
        "|---:|---|---:|---:|---:|---:|---:|---:|",
    ]
    for row in rate_rows:
        rate_text = f"{row['conflict_rate_percent']:.2f}%" if row["conflict_rate_percent"] is not None else "INSUFFICIENT_SAMPLE"
        ci_text = (f"{row['poisson_exact_95_lower_percent']:.2f}–{row['poisson_exact_95_upper_percent']:.2f}%"
                   if row["poisson_exact_95_lower_percent"] is not None else "INSUFFICIENT_SAMPLE")
        section.append(
            f"| {row['radius_px']}px | {row['crosswalk']} | {row['manual_pedestrian_exposure']} | "
            f"{row['pet_lt_1_5s_count_before_duplicate_exclusion']} | {row['bicycle_motorcycle_duplicates_excluded']} | "
            f"{row['pet_lt_1_5s_count_after_duplicate_exclusion']} | {rate_text} | {ci_text} |"
        )
    section.extend([
        "",
        "제외 CSV: `bicycle_motorcycle_duplicates_excluded.csv`. 상충률 CSV: `conflict_rate_by_crosswalk_radius.csv`.",
        "",
    ])
    REPORT.write_text(report.rstrip() + "\n\n" + "\n".join(section), encoding="utf-8")
    meta_path = OUTPUT / "summary.meta.json"
    metadata = json.loads(meta_path.read_text(encoding="utf-8"))
    script_path = Path(__file__).resolve()
    metadata["supplement"] = {
        "script": str(script_path.relative_to(ROOT)),
        "script_sha256": sha256(script_path),
        "source_events_sha256": sha256(EVENTS),
        "duplicate_exclusion_rule": "bicycle-motorcycle pair; all of path-crossing-time, circle-entry-time, circle-exit-time absolute differences are strictly <0.2 s",
        "excluded_event_count_by_radius": {
            str(radius): sum(row["radius_px"] == str(radius) for row in excluded)
            for radius in RADIUS_VALUES
        },
        "manual_pedestrian_exposure": ({**PEDESTRIAN_EXPOSURE, "ALL": sum(PEDESTRIAN_EXPOSURE.values())}
                   if exposure_cfg is not None else None),
        "rate_method": "PET<1.5 s event count after duplicate exclusion / manual pedestrian exposure; exact Poisson 95% Garwood interval",
    }
    metadata["pipeline_config"] = {"path": str(config_path.relative_to(ROOT)),
                                   "sha256": sha256(config_path)}
    metadata["pet_scope_config"] = {"path": args.roi_config,
                                     "sha256": sha256(ROOT / args.roi_config)}
    metadata["comparison_scope"] = scope_config["comparison"]
    metadata["files"][EXCLUDED.relative_to(OUTPUT).as_posix()] = sha256(EXCLUDED)
    metadata["files"][RATES.relative_to(OUTPUT).as_posix()] = sha256(RATES)
    metadata["files"][REPORT.relative_to(OUTPUT).as_posix()] = sha256(REPORT)
    meta_path.write_text(json.dumps(metadata, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"excluded_events={len(excluded)} rate_rows={len(rate_rows)}")
    print("64px requested IDs:", ", ".join(sorted(row["event_id"] for row in excluded
                                                   if row["radius_px"] == "64")))


if __name__ == "__main__":
    main()
