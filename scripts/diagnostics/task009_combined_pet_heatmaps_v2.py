"""Re-register TASK-009 PET conflict points with cyclic/reversed vertex matching."""

from __future__ import annotations

import csv
import hashlib
import itertools
import json
from pathlib import Path

import cv2
import numpy as np


ROOT = Path(__file__).resolve().parents[2]
CLIPS = tuple(f"DJI_{number:04d}" for number in range(481, 489))
CROSSWALKS = ("crosswalk_northwest", "crosswalk_southwest", "crosswalk_east")
ROI_PATH = ROOT / "data/calibration/jaywalk_roi_2026-11-11.json"
RESULTS = ROOT / "outputs/task009/final_pipeline/pet_dei_20261113_v2"
EVENTS_PATH = RESULTS / "pet_interactions_v2.csv"
EXCLUSIONS_PATH = RESULTS / "bicycle_motorcycle_duplicates_excluded.csv"
OUT = RESULTS / "heatmaps_combined_v2"
REFERENCE = "DJI_0481"
PRIMARY_RADIUS_PX = 64


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def read_csv(path: Path) -> list[dict[str, str]]:
    with path.open(encoding="utf-8-sig", newline="") as stream:
        return list(csv.DictReader(stream))


def write_csv(path: Path, rows: list[dict[str, object]], fields: list[str]) -> None:
    with path.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def cyclic_orders() -> list[tuple[int, ...]]:
    orders = set()
    base = tuple(range(4))
    for direction in (base, tuple(reversed(base))):
        for offset in range(4):
            orders.add(direction[offset:] + direction[:offset])
    return sorted(orders)


def select_correspondence(source: np.ndarray, reference: np.ndarray) -> tuple[tuple[int, ...], float]:
    """Choose among 8 cyclic/reversed orders after independent centroid alignment."""
    source_centered = source - source.mean(axis=0)
    reference_centered = reference - reference.mean(axis=0)
    options = []
    for order in cyclic_orders():
        reordered = source_centered[list(order)]
        score = float(np.linalg.norm(reordered - reference_centered, axis=1).sum())
        options.append((score, order))
    score, order = min(options, key=lambda item: (item[0], item[1]))
    return order, score


def estimate_homographies(roi_data: dict) -> tuple[dict[str, np.ndarray], list[dict[str, object]], list[dict[str, object]]]:
    reference_by_crosswalk = {
        crosswalk: np.asarray(roi_data["clips"][REFERENCE]["polygons"][crosswalk]["points"], dtype=np.float64)
        for crosswalk in CROSSWALKS
    }
    homographies: dict[str, np.ndarray] = {}
    residual_rows: list[dict[str, object]] = []
    selected_rows: list[dict[str, object]] = []
    for clip in CLIPS:
        source_parts = []
        reference_parts = []
        selected_for_clip: dict[str, str] = {}
        for crosswalk in CROSSWALKS:
            source = np.asarray(roi_data["clips"][clip]["polygons"][crosswalk]["points"], dtype=np.float64)
            reference = reference_by_crosswalk[crosswalk]
            if source.shape != (4, 2) or reference.shape != (4, 2):
                raise ValueError(f"Expected four corners for {clip}/{crosswalk}, got {source.shape}/{reference.shape}")
            if clip == REFERENCE:
                order, score = (0, 1, 2, 3), 0.0
            else:
                order, score = select_correspondence(source, reference)
            source_parts.append(source[list(order)])
            reference_parts.append(reference)
            order_label = ">".join(f"P{index + 1}" for index in order)
            selected_for_clip[crosswalk] = order_label
            selected_rows.append({
                "clip_id": clip,
                "crosswalk_id": crosswalk,
                "selected_source_vertex_order": order_label,
                "centroid_aligned_distance_sum_px": round(score, 6),
                "method": "minimum_sum_euclidean_distance_after_centroid_alignment; 8 cyclic/reversed permutations",
            })
        source_all = np.concatenate(source_parts, axis=0)
        reference_all = np.concatenate(reference_parts, axis=0)
        if clip == REFERENCE:
            matrix = np.eye(3, dtype=np.float64)
        else:
            matrix, _ = cv2.findHomography(source_all, reference_all, method=0)
            if matrix is None:
                raise RuntimeError(f"Could not estimate least-squares homography for {clip}")
        projected = cv2.perspectiveTransform(source_all.reshape(1, -1, 2), matrix).reshape(-1, 2)
        errors = np.linalg.norm(projected - reference_all, axis=1)
        homographies[clip] = matrix
        residual_rows.append({
            "clip_id": clip,
            "reference_clip": REFERENCE,
            "control_point_count": len(source_all),
            "selected_northwest_order": selected_for_clip["crosswalk_northwest"],
            "selected_southwest_order": selected_for_clip["crosswalk_southwest"],
            "selected_east_order": selected_for_clip["crosswalk_east"],
            "mean_reprojection_residual_px": round(float(errors.mean()), 6),
            "max_reprojection_residual_px": round(float(errors.max()), 6),
            "estimation": "least_squares_no_RANSAC",
        })
    return homographies, residual_rows, selected_rows


def render_heatmap(background: np.ndarray, points: list[tuple[float, float]], title: str, output: Path) -> None:
    density = np.zeros(background.shape[:2], dtype=np.float32)
    for point_x, point_y in points:
        x = min(density.shape[1] - 1, max(0, round(point_x)))
        y = min(density.shape[0] - 1, max(0, round(point_y)))
        cv2.circle(density, (x, y), 1, 1.0, -1)
    density = cv2.GaussianBlur(density, (0, 0), 35)
    if float(density.max()) > 0:
        normalized = np.uint8(np.clip(density / density.max() * 255, 0, 255))
        colors = cv2.applyColorMap(normalized, cv2.COLORMAP_JET)
        alpha = (normalized.astype(np.float32) / 255.0 * 0.72)[..., None]
        composite = np.uint8(background * (1.0 - alpha) + colors * alpha)
    else:
        composite = background.copy()
    cv2.putText(composite, title, (45, 70), cv2.FONT_HERSHEY_SIMPLEX, 1.5, (255, 255, 255), 5, cv2.LINE_AA)
    cv2.putText(composite, title, (45, 70), cv2.FONT_HERSHEY_SIMPLEX, 1.5, (20, 20, 20), 2, cv2.LINE_AA)
    if not cv2.imwrite(str(output), composite, [cv2.IMWRITE_JPEG_QUALITY, 94]):
        raise OSError(f"Could not write heatmap: {output}")


def main() -> None:
    if OUT.exists():
        raise FileExistsError(f"Refusing to overwrite corrected combined heatmaps: {OUT}")
    roi_data = json.loads(ROI_PATH.read_text(encoding="utf-8"))
    homographies, residual_rows, selected_rows = estimate_homographies(roi_data)
    excluded_rows = [row for row in read_csv(EXCLUSIONS_PATH) if int(row["radius_px"]) == PRIMARY_RADIUS_PX]
    excluded_ids = {row["event_id"] for row in excluded_rows}
    events = [row for row in read_csv(EVENTS_PATH)
              if int(row["radius_px"]) == PRIMARY_RADIUS_PX and row["event_id"] not in excluded_ids]
    background_path = ROOT / "outputs/task009/roi_preparation_20261111" / f"{REFERENCE}_mid_source.png"
    background = cv2.imread(str(background_path))
    if background is None:
        raise FileNotFoundError(background_path)
    output_points = {"pet_lt_1_5s": [], "pet_le_5s": []}
    transformed_rows = []
    for event in events:
        point = np.asarray([[[float(event["intersection_x_px"]), float(event["intersection_y_px"])]]], dtype=np.float64)
        transformed = cv2.perspectiveTransform(point, homographies[event["clip_id"]])[0, 0]
        transformed_rows.append({
            "event_id": event["event_id"], "clip_id": event["clip_id"],
            "crosswalk": event["crosswalk_id"], "pet_seconds": event["pet_seconds"],
            "reference_x_px": round(float(transformed[0]), 6),
            "reference_y_px": round(float(transformed[1]), 6),
        })
        output_points["pet_le_5s"].append((float(transformed[0]), float(transformed[1])))
        if float(event["pet_seconds"]) < 1.5:
            output_points["pet_lt_1_5s"].append((float(transformed[0]), float(transformed[1])))

    OUT.mkdir(parents=True)
    write_csv(OUT / "vertex_correspondence.csv", selected_rows, list(selected_rows[0]))
    write_csv(OUT / "homography_reprojection_residuals.csv", residual_rows, list(residual_rows[0]))
    write_csv(OUT / "transformed_conflict_points_r64.csv", transformed_rows, list(transformed_rows[0]))
    render_heatmap(background, output_points["pet_lt_1_5s"],
                   f"Combined conflict points: PET < 1.5 s (n={len(output_points['pet_lt_1_5s'])})",
                   OUT / "combined_pet_lt_1_5s_r64.jpg")
    render_heatmap(background, output_points["pet_le_5s"],
                   f"Combined conflict points: PET <= 5 s (n={len(output_points['pet_le_5s'])})",
                   OUT / "combined_pet_le_5s_r64.jpg")
    (OUT / "homographies.json").write_text(json.dumps([
        {"clip_id": clip, "homography_3x3": matrix.tolist()} for clip, matrix in homographies.items()
    ], ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    report = [
        "# 8클립 통합 PET heatmap v2 — 꼭짓점 순서 보정",
        "",
        f"- 참조 좌표계·배경: {REFERENCE} 중간 프레임 source pixel.",
        "- 횡단보도별 4점의 순환 4가지와 역순 4가지, 총 8개 배열을 시험했다. 각 배열은 점군 중심을 각각 원점에 맞춘 뒤 DJI_0481의 대응 꼭짓점까지 유클리드 거리 합이 최소인 순서로 선택했다.",
        "- 선택한 꼭짓점 대응 12쌍으로 RANSAC 없이 최소제곱 homography를 추정했다. ROI JSON은 수정하지 않았다.",
        "- 반경 64px PET 이벤트에서 이륜차 중복 제외 4건을 제거했다. PET<1.5초 11건, PET≤5초 39건으로 heatmap을 생성했다.",
        "",
        "## 클립별 선택 배열 및 재투영 잔차",
        "",
        "배열 표기는 원본 JSON `points` 배열의 1-based 인덱스(P1–P4)다. 잔차는 12개 대응점에 대한 최소제곱 homography 적용 후 평균·최대 유클리드 거리다.",
        "",
        "| 클립 | NW 선택 순서 | SW 선택 순서 | E 선택 순서 | 평균 잔차 (px) | 최대 잔차 (px) |",
        "|---|---|---|---|---:|---:|",
    ]
    for row in residual_rows:
        report.append(
            f"| {row['clip_id']} | {row['selected_northwest_order']} | {row['selected_southwest_order']} | "
            f"{row['selected_east_order']} | {row['mean_reprojection_residual_px']:.3f} | {row['max_reprojection_residual_px']:.3f} |"
        )
    report.extend([
        "",
        "## 파일",
        "",
        "- `combined_pet_lt_1_5s_r64.jpg`, `combined_pet_le_5s_r64.jpg`: 통합 heatmap 2종.",
        "- `vertex_correspondence.csv`: 횡단보도별 선택 배열과 중심 정렬 거리 점수.",
        "- `homography_reprojection_residuals.csv`, `homographies.json`, `transformed_conflict_points_r64.csv`: 잔차, 변환 행렬, 사건 변환 좌표.",
        "",
        "재투영 잔차는 대응 꼭짓점에서의 적합 잔차이며, 프레임별 드론 흔들림이나 장면의 비평면 왜곡을 보정한 오차는 아니다.",
        "",
    ])
    (OUT / "report.md").write_text("\n".join(report), encoding="utf-8")

    inventory = {path.name: sha256(path) for path in sorted(OUT.iterdir()) if path.is_file() and path.name != "summary.meta.json"}
    script = Path(__file__).resolve()
    meta = {
        "schema": "stu_task009_combined_pet_heatmaps_v2",
        "script": str(script.relative_to(ROOT)),
        "script_sha256": sha256(script),
        "reference_clip": REFERENCE,
        "coordinate_reference": "DJI_0481 source pixel mid-frame",
        "vertex_matching": "for each crosswalk, select minimum centered Euclidean-distance sum among 8 cyclic/reversed vertex permutations",
        "control_points_per_clip": 12,
        "homography_method": "cv2.findHomography(method=0), least-squares DLT, no RANSAC",
        "radius_px": PRIMARY_RADIUS_PX,
        "excluded_event_ids": sorted(excluded_ids),
        "used_event_counts": {"pet_lt_1_5s": len(output_points["pet_lt_1_5s"]), "pet_le_5s": len(output_points["pet_le_5s"])},
        "input_sha256": {
            str(ROI_PATH.relative_to(ROOT)): sha256(ROI_PATH),
            str(EVENTS_PATH.relative_to(ROOT)): sha256(EVENTS_PATH),
            str(EXCLUSIONS_PATH.relative_to(ROOT)): sha256(EXCLUSIONS_PATH),
            str(background_path.relative_to(ROOT)): sha256(background_path),
        },
        "files": inventory,
    }
    (OUT / "summary.meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"output": str(OUT.relative_to(ROOT)), "events": meta["used_event_counts"],
                      "residuals": residual_rows}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
