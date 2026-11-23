"""Reproduce the fixed v6 conflict-density style from before-period events."""
from __future__ import annotations

import csv
import hashlib
import json
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[2]
POINTS = ROOT / "outputs/task009/final_pipeline/pet_dei_20261113_v2/heatmaps_combined_v2/transformed_conflict_points_r64.csv"
BACKGROUND = ROOT / "outputs/task009/roi_preparation_20261111/DJI_0481_mid_source.png"
REFERENCE = ROOT / "outputs/task009/final_pipeline/pet_dei_20261113_v2/heatmaps_final_v6/conflict_density_v6.png"
OUTPUT = ROOT / "outputs/task009/final_pipeline/pet_dei_20261113_v2/heatmaps_final_v6_reproduced/conflict_density_v6.png"


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main() -> None:
    frame = cv2.imread(str(BACKGROUND), cv2.IMREAD_COLOR)
    if frame is None:
        raise FileNotFoundError(BACKGROUND)
    height, width = frame.shape[:2]
    density = np.zeros((height, width), dtype=np.float32)
    with POINTS.open(encoding="utf-8-sig", newline="") as stream:
        for row in csv.DictReader(stream):
            x, y = int(round(float(row["reference_x_px"]))), int(round(float(row["reference_y_px"])))
            if 0 <= x < width and 0 <= y < height:
                density[y, x] += 1.0
    density = cv2.GaussianBlur(density, (0, 0), sigmaX=35, sigmaY=35)
    dmax = float(density.max())
    d = density / dmax if dmax > 0 else density
    # Map normalized density d into the retained JET LUT interval [0.15, 1.0].
    color_value = 0.15 + np.clip(d, 0, 1) * (1.0 - 0.15)
    jet = cv2.applyColorMap(np.uint8(np.round(color_value * 255)), cv2.COLORMAP_JET)
    alpha = np.where(d < 0.01, 0.0, np.where(d < 0.20, 0.85 * (d / 0.20) ** 0.8, 0.85))
    bg = np.clip(frame.astype(np.float32) * 0.8, 0, 255)
    result = np.clip(bg * (1.0 - alpha[..., None]) + jet.astype(np.float32) * alpha[..., None], 0, 255).astype(np.uint8)
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    if not cv2.imwrite(str(OUTPUT), result):
        raise OSError(f"Could not write {OUTPUT}")
    old = cv2.imread(str(REFERENCE), cv2.IMREAD_COLOR)
    new = cv2.imread(str(OUTPUT), cv2.IMREAD_COLOR)
    active = d >= 0.01
    differences = np.abs(old.astype(np.int16) - new.astype(np.int16))[active]
    comparison = {"reference": str(REFERENCE.relative_to(ROOT)), "reproduction": str(OUTPUT.relative_to(ROOT)),
                  "same_dimensions": old.shape == new.shape,
                  "density_threshold": 0.01,
                  "density_ge_0_01_pixel_count": int(active.sum()),
                  "mean_absolute_pixel_difference_d_ge_0_01": float(differences.mean()),
                  "maximum_absolute_pixel_difference_d_ge_0_01": int(differences.max()),
                  "reference_sha256": sha256(REFERENCE), "reproduction_sha256": sha256(OUTPUT),
                  "input_sha256": {str(POINTS.relative_to(ROOT)): sha256(POINTS), str(BACKGROUND.relative_to(ROOT)): sha256(BACKGROUND)}}
    OUTPUT.with_suffix(".meta.json").write_text(json.dumps(comparison, indent=2) + "\n", encoding="utf-8")
    # Side-by-side visual review artifact with concise panel labels.
    panel_h = 80
    label = np.zeros((panel_h, width * 2, 3), dtype=np.uint8)
    cv2.putText(label, "Original v6", (24, 54), cv2.FONT_HERSHEY_SIMPLEX, 1.2, (255, 255, 255), 2, cv2.LINE_AA)
    cv2.putText(label, "Reproduction", (width + 24, 54), cv2.FONT_HERSHEY_SIMPLEX, 1.2, (255, 255, 255), 2, cv2.LINE_AA)
    joined = np.hstack((old, new))
    comparison_image = np.vstack((label, joined))
    comparison_path = OUTPUT.parent / "conflict_density_v6_side_by_side.png"
    cv2.imwrite(str(comparison_path), comparison_image)
    comparison["side_by_side"] = str(comparison_path.relative_to(ROOT))
    OUTPUT.with_suffix(".meta.json").write_text(json.dumps(comparison, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(comparison, indent=2))


if __name__ == "__main__":
    main()
