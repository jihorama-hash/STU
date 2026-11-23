"""Register TASK-009 clip conflict points and render combined PET heatmaps."""

from __future__ import annotations

import csv
import hashlib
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
OUT = RESULTS / "heatmaps_combined"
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


def estimate_homographies(roi_data: dict) -> tuple[dict[str, np.ndarray], list[dict[str, object]]]:
    reference = np.asarray([
        point
        for crosswalk in CROSSWALKS
        for point in roi_data["clips"][REFERENCE]["polygons"][crosswalk]["points"]
    ], dtype=np.float64)
    homographies: dict[str, np.ndarray] = {}
    residual_rows = []
    for clip in CLIPS:
        source = np.asarray([
            point
            for crosswalk in CROSSWALKS
            for point in roi_data["clips"][clip]["polygons"][crosswalk]["points"]
        ], dtype=np.float64)
        if source.shape != (12, 2) or reference.shape != (12, 2):
            raise ValueError(f"Expected 12 corresponding vertices; got {clip}={source.shape}, ref={reference.shape}")
        if clip == REFERENCE:
            matrix = np.eye(3, dtype=np.float64)
        else:
            matrix, _ = cv2.findHomography(source, reference, method=0)
            if matrix is None:
                raise RuntimeError(f"Could not estimate least-squares homography for {clip}")
        projected = cv2.perspectiveTransform(source.reshape(1, -1, 2), matrix).reshape(-1, 2)
        errors = np.linalg.norm(projected - reference, axis=1)
        homographies[clip] = matrix
        residual_rows.append({
            "clip_id": clip,
            "reference_clip": REFERENCE,
            "control_point_count": len(source),
            "mean_reprojection_residual_px": round(float(errors.mean()), 6),
            "max_reprojection_residual_px": round(float(errors.max()), 6),
            "estimation": "least_squares_no_RANSAC",
        })
    return homographies, residual_rows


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
        raise FileExistsError(f"Refusing to overwrite combined heatmaps: {OUT}")
    roi_data = json.loads(ROI_PATH.read_text(encoding="utf-8"))
    homographies, residual_rows = estimate_homographies(roi_data)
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
        point = np.asarray([[[float(event["intersection_x_px"]), float(event["intersection_y_px"])] ]], dtype=np.float64)
        transformed = cv2.perspectiveTransform(point, homographies[event["clip_id"]])[0, 0]
        record = {
            "event_id": event["event_id"],
            "clip_id": event["clip_id"],
            "crosswalk": event["crosswalk_id"],
            "pet_seconds": event["pet_seconds"],
            "reference_x_px": round(float(transformed[0]), 6),
            "reference_y_px": round(float(transformed[1]), 6),
        }
        transformed_rows.append(record)
        output_points["pet_le_5s"].append((float(transformed[0]), float(transformed[1])))
        if float(event["pet_seconds"]) < 1.5:
            output_points["pet_lt_1_5s"].append((float(transformed[0]), float(transformed[1])))

    OUT.mkdir(parents=True)
    residual_path = OUT / "homography_reprojection_residuals.csv"
    write_csv(residual_path, residual_rows, list(residual_rows[0]))
    transformed_path = OUT / "transformed_conflict_points_r64.csv"
    write_csv(transformed_path, transformed_rows, list(transformed_rows[0]) if transformed_rows else [
        "event_id", "clip_id", "crosswalk", "pet_seconds", "reference_x_px", "reference_y_px"
    ])
    render_heatmap(background, output_points["pet_lt_1_5s"],
                   f"Combined conflict points: PET < 1.5 s (n={len(output_points['pet_lt_1_5s'])})",
                   OUT / "combined_pet_lt_1_5s_r64.jpg")
    render_heatmap(background, output_points["pet_le_5s"],
                   f"Combined conflict points: PET <= 5 s (n={len(output_points['pet_le_5s'])})",
                   OUT / "combined_pet_le_5s_r64.jpg")

    matrix_rows = []
    for clip, matrix in homographies.items():
        matrix_rows.append({"clip_id": clip, "homography_3x3": matrix.tolist()})
    (OUT / "homographies.json").write_text(json.dumps(matrix_rows, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    report = [
        "# 8클립 통합 PET heatmap",
        "",
        f"- 참조 좌표계·배경: {REFERENCE} 중간 프레임 source pixel.",
        "- 각 클립의 crosswalk_northwest/southwest/east 꼭짓점(P1–P4, 총 12점)을 DJI_0481의 동일 꼭짓점에 대응하고, RANSAC 없이 최소제곱 homography를 추정했다.",
        "- 통합은 반경 64px PET 이벤트를 대상으로 하며, bicycle–motorcycle 중복 제외 CSV의 64px 이벤트 4건을 제거했다. PET<1.5초 heatmap은 해당 조건 이벤트만, PET≤5초 heatmap은 전체 유효 상호작용을 사용했다.",
        "- 교차점 좌표를 클립별 homography로 참조 좌표에 변환했다. 열지도는 같은 참조 배경 좌표에서 Gaussian sigma=35px로 평활화했다.",
        "",
        "## 클립별 재투영 잔차",
        "",
        "| 클립 | 대응 꼭짓점 수 | 평균 잔차 (px) | 최대 잔차 (px) |",
        "|---|---:|---:|---:|",
    ]
    for row in residual_rows:
        report.append(f"| {row['clip_id']} | {row['control_point_count']} | {row['mean_reprojection_residual_px']:.3f} | {row['max_reprojection_residual_px']:.3f} |")
    report.extend([
        "",
        "## 파일",
        "",
        "- `combined_pet_lt_1_5s_r64.jpg`: PET<1.5초 통합 heatmap.",
        "- `combined_pet_le_5s_r64.jpg`: PET≤5초 통합 heatmap.",
        "- `transformed_conflict_points_r64.csv`: 변환된 사건 좌표.",
        "- `homographies.json`, `homography_reprojection_residuals.csv`: 변환 행렬과 대응점 잔차.",
        "",
        "재투영 잔차는 꼭짓점 대응점에서 계산한 적합 잔차이며, 실제 프레임 전체의 드론 흔들림이나 장면 왜곡을 보정한 오차가 아니다. 기준점 외부에서 homography가 외삽되는 위치의 오차는 더 클 수 있다.",
        "",
    ])
    report_path = OUT / "report.md"
    report_path.write_text("\n".join(report), encoding="utf-8")

    inventory = {path.name: sha256(path) for path in sorted(OUT.iterdir()) if path.is_file() and path.name != "summary.meta.json"}
    meta = {
        "schema": "stu_task009_combined_pet_heatmaps_v1",
        "script": str(Path(__file__).resolve().relative_to(ROOT)),
        "script_sha256": sha256(Path(__file__).resolve()),
        "reference_clip": REFERENCE,
        "coordinate_reference": "DJI_0481 source pixel mid-frame",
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
    parent_meta_path = RESULTS / "summary.meta.json"
    parent_meta = json.loads(parent_meta_path.read_text(encoding="utf-8"))
    for path in sorted(OUT.rglob("*")):
        if path.is_file():
            parent_meta["files"][path.relative_to(RESULTS).as_posix()] = sha256(path)
    parent_meta["combined_heatmaps"] = {
        "directory": str(OUT.relative_to(ROOT)),
        "metadata": str((OUT / "summary.meta.json").relative_to(ROOT)),
        "method": "12 crosswalk vertices per clip, least-squares homography without RANSAC",
        "reference_clip": REFERENCE,
    }
    parent_meta_path.write_text(json.dumps(parent_meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"output": str(OUT.relative_to(ROOT)), "events": meta["used_event_counts"],
                      "residuals": residual_rows}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
