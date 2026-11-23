"""Render presentation-ready cropped TASK-009 combined PET heatmaps."""

from __future__ import annotations

import csv
import hashlib
import json
import subprocess
from pathlib import Path

import cv2
import matplotlib
import matplotlib.pyplot
import numpy as np
from matplotlib import font_manager
from matplotlib.colors import Normalize
from matplotlib.patches import Patch
from scipy.ndimage import gaussian_filter


ROOT = Path(__file__).resolve().parents[2]
RESULTS = ROOT / "outputs/task009/final_pipeline/pet_dei_20261113_v2"
INPUT_POINTS = RESULTS / "heatmaps_combined_v2/transformed_conflict_points_r64.csv"
ROI_JSON = ROOT / "data/calibration/jaywalk_roi_2026-11-11.json"
BACKGROUND_PATH = ROOT / "outputs/task009/roi_preparation_20261111/DJI_0481_mid_source.png"
OUTPUT = RESULTS / "heatmaps_final"
CLIP_ID = "DJI_0481"
RADIUS_PX = 64
MARGIN_PX = 150
KERNEL_SIGMA_PX = 64
LOW_DENSITY_CUTOFF_FRACTION = 0.035
PET_THRESHOLD_S = 1.5
CROSSWALKS = {"NW": "crosswalk_northwest", "SW": "crosswalk_southwest", "E": "crosswalk_east"}
EXPECTED_COUNTS = {"NW": (1, 0), "SW": (16, 3), "E": (22, 8)}


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def read_csv(path: Path) -> list[dict[str, str]]:
    with path.open(encoding="utf-8-sig", newline="") as stream:
        return list(csv.DictReader(stream))


def choose_font() -> tuple[str, bool]:
    available = {font.name for font in font_manager.fontManager.ttflist}
    for candidate in ("NanumGothic", "Noto Sans CJK KR", "Noto Sans KR", "Malgun Gothic"):
        if candidate in available:
            return candidate, True
    return "DejaVu Sans", False


def density_map(points: list[dict[str, str]], x0: int, y0: int, width: int, height: int) -> np.ndarray:
    impulses = np.zeros((height, width), dtype=np.float32)
    for row in points:
        x = int(round(float(row["reference_x_px"]))) - x0
        y = int(round(float(row["reference_y_px"]))) - y0
        if 0 <= x < width and 0 <= y < height:
            impulses[y, x] += 1.0
    return gaussian_filter(impulses, sigma=KERNEL_SIGMA_PX, mode="constant")


def draw_roi_outlines(ax, roi_polygons: dict[str, np.ndarray], labels: dict[str, str]) -> None:
    for short_name, polygon in roi_polygons.items():
        closed = np.vstack([polygon, polygon[0]])
        ax.plot(closed[:, 0], closed[:, 1], color="white", linewidth=1.15, alpha=0.95, zorder=5)
        center = polygon.mean(axis=0)
        ax.annotate(labels[short_name], xy=center, xytext=(0, -22), textcoords="offset points",
                    color="white", fontsize=11, fontweight="bold", ha="center", va="top",
                    bbox={"boxstyle": "round,pad=0.24", "facecolor": "black", "alpha": 0.62, "edgecolor": "none"},
                    zorder=7)


def add_points(ax, rows: list[dict[str, str]]) -> None:
    near = [row for row in rows if float(row["pet_seconds"]) < PET_THRESHOLD_S]
    other = [row for row in rows if PET_THRESHOLD_S <= float(row["pet_seconds"]) <= 5.0]
    for subset, color, size in ((other, "#ff9418", 54), (near, "#ed1c24", 60)):
        if subset:
            ax.scatter([float(row["reference_x_px"]) for row in subset],
                       [float(row["reference_y_px"]) for row in subset],
                       s=size, c=color, edgecolors="white", linewidths=0.65, zorder=6)


def style_axis(ax, background_crop: np.ndarray, density: np.ndarray, norm: Normalize,
               x0: int, x1: int, y0: int, y1: int,
               roi_polygons: dict[str, np.ndarray], label_text: dict[str, str],
               events: list[dict[str, str]]) -> None:
    ax.imshow(background_crop, extent=(x0, x1, y1, y0), interpolation="nearest", zorder=0)
    cutoff = norm.vmin
    alpha = np.where(density >= cutoff,
                     0.58 * np.clip((density - cutoff) / max(norm.vmax - cutoff, 1e-12), 0, 1) ** 0.65,
                     0.0)
    ax.imshow(density, extent=(x0, x1, y1, y0), cmap="magma", norm=norm,
              alpha=alpha, interpolation="nearest", zorder=2)
    draw_roi_outlines(ax, roi_polygons, label_text)
    add_points(ax, events)
    ax.set_xlim(x0, x1)
    ax.set_ylim(y1, y0)
    ax.set_aspect("equal", adjustable="box")
    ax.set_axis_off()


def main() -> None:
    if OUTPUT.exists():
        raise FileExistsError(f"Refusing to overwrite final heatmaps: {OUTPUT}")
    events = read_csv(INPUT_POINTS)
    roi_data = json.loads(ROI_JSON.read_text(encoding="utf-8"))
    background = cv2.imread(str(BACKGROUND_PATH), cv2.IMREAD_COLOR)
    if background is None:
        raise FileNotFoundError(BACKGROUND_PATH)
    background = cv2.cvtColor(background, cv2.COLOR_BGR2RGB)

    roi_polygons = {
        short: np.asarray(roi_data["clips"][CLIP_ID]["polygons"][roi_name]["points"], dtype=np.float64)
        for short, roi_name in CROSSWALKS.items()
    }
    all_vertices = np.concatenate(list(roi_polygons.values()), axis=0)
    x0 = max(0, int(np.floor(all_vertices[:, 0].min() - MARGIN_PX)))
    x1 = min(background.shape[1], int(np.ceil(all_vertices[:, 0].max() + MARGIN_PX)))
    y0 = max(0, int(np.floor(all_vertices[:, 1].min() - MARGIN_PX)))
    y1 = min(background.shape[0], int(np.ceil(all_vertices[:, 1].max() + MARGIN_PX)))
    background_crop = background[y0:y1, x0:x1]
    crop_height, crop_width = background_crop.shape[:2]

    per_crosswalk_counts = {}
    for short in CROSSWALKS:
        subset = [row for row in events if row["crosswalk"] == short]
        near_n = sum(float(row["pet_seconds"]) < PET_THRESHOLD_S for row in subset)
        total_n = sum(float(row["pet_seconds"]) <= 5.0 for row in subset)
        per_crosswalk_counts[short] = {"pet_lt_1_5s": near_n, "pet_le_5s": total_n}
        if (total_n, near_n) != EXPECTED_COUNTS[short]:
            raise ValueError(f"Unexpected {short} counts {(total_n, near_n)}; expected {EXPECTED_COUNTS[short]}")
    near_events = [row for row in events if float(row["pet_seconds"]) < PET_THRESHOLD_S]
    all_events = [row for row in events if float(row["pet_seconds"]) <= 5.0]
    if len(near_events) != 11 or len(all_events) != 39:
        raise ValueError(f"Expected 11 and 39 events, got {len(near_events)} and {len(all_events)}")

    near_density = density_map(near_events, x0, y0, crop_width, crop_height)
    all_density = density_map(all_events, x0, y0, crop_width, crop_height)
    shared_max = float(max(near_density.max(), all_density.max()))
    shared_cutoff = shared_max * LOW_DENSITY_CUTOFF_FRACTION
    norm = Normalize(vmin=shared_cutoff, vmax=shared_max)

    font_name, has_korean = choose_font()
    matplotlib.rcParams["font.family"] = font_name
    matplotlib.rcParams["axes.unicode_minus"] = False
    if has_korean:
        near_title = "PET < 1.5 s 상충 지점 (8클립, 29.3분, n=11)"
        all_title = "PET ≤ 5 s 상호작용 지점 (n=39)"
        colorbar_label = "사건 밀도 (건/픽셀²)"
    else:
        near_title = "PET < 1.5 s Conflict Points (8 clips, 29.3 min, n=11)"
        all_title = "PET <= 5 s Interaction Points (n=39)"
        colorbar_label = "Event density (events/pixel²)"

    label_text_by_kind = {
        "near": {short: f"{short} n={per_crosswalk_counts[short]['pet_lt_1_5s']}" for short in CROSSWALKS},
        "all": {short: f"{short} n={per_crosswalk_counts[short]['pet_le_5s']}" for short in CROSSWALKS},
    }
    OUTPUT.mkdir(parents=True)
    figure_paths = []
    specs = [
        ("pet_lt_1_5s", near_density, near_events, near_title, "near"),
        ("pet_le_5s", all_density, all_events, all_title, "all"),
    ]
    for name, density, subset, title, label_kind in specs:
        fig, ax = matplotlib.pyplot.subplots(figsize=(13.5, 8.5), constrained_layout=True)
        style_axis(ax, background_crop, density, norm, x0, x1, y0, y1,
                   roi_polygons, label_text_by_kind[label_kind], subset)
        ax.set_title(title, fontsize=16, pad=14)
        scalar = matplotlib.cm.ScalarMappable(norm=norm, cmap="magma")
        scalar.set_array([])
        colorbar = fig.colorbar(scalar, ax=ax, fraction=0.035, pad=0.025)
        colorbar.set_label(colorbar_label, fontsize=10)
        fig.legend(handles=[Patch(facecolor="#ed1c24", edgecolor="white", label="PET < 1.5 s"),
                            Patch(facecolor="#ff9418", edgecolor="white", label="1.5–5 s")],
                   loc="lower center", ncol=2, frameon=False, bbox_to_anchor=(0.5, -0.015))
        path = OUTPUT / f"{name}.png"
        fig.savefig(path, dpi=300, bbox_inches="tight", facecolor="white")
        matplotlib.pyplot.close(fig)
        figure_paths.append(path)

    fig, axes = matplotlib.pyplot.subplots(1, 2, figsize=(24, 9), constrained_layout=True)
    for ax, (_, density, subset, title, label_kind) in zip(axes, specs):
        style_axis(ax, background_crop, density, norm, x0, x1, y0, y1,
                   roi_polygons, label_text_by_kind[label_kind], subset)
        ax.set_title(title, fontsize=14, pad=12)
    scalar = matplotlib.cm.ScalarMappable(norm=norm, cmap="magma")
    scalar.set_array([])
    colorbar = fig.colorbar(scalar, ax=axes, fraction=0.025, pad=0.018)
    colorbar.set_label(colorbar_label, fontsize=10)
    fig.legend(handles=[Patch(facecolor="#ed1c24", edgecolor="white", label="PET < 1.5 s"),
                        Patch(facecolor="#ff9418", edgecolor="white", label="1.5–5 s")],
               loc="lower center", ncol=2, frameon=False, bbox_to_anchor=(0.5, -0.02))
    comparison_path = OUTPUT / "comparison_side_by_side.png"
    fig.savefig(comparison_path, dpi=300, bbox_inches="tight", facecolor="white")
    matplotlib.pyplot.close(fig)
    figure_paths.append(comparison_path)

    summary_rows = []
    for short in CROSSWALKS:
        summary_rows.append({"crosswalk": short,
                             "pet_lt_1_5s_count": per_crosswalk_counts[short]["pet_lt_1_5s"],
                             "pet_le_5s_count": per_crosswalk_counts[short]["pet_le_5s"]})
    with (OUTPUT / "counts_by_crosswalk.csv").open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(summary_rows[0]))
        writer.writeheader()
        writer.writerows(summary_rows)

    script = Path(__file__).resolve()
    meta = {
        "schema": "stu_task009_heatmaps_final_v1",
        "script": str(script.relative_to(ROOT)),
        "script_sha256": sha256(script),
        "inputs": {
            str(INPUT_POINTS.relative_to(ROOT)): sha256(INPUT_POINTS),
            str(ROI_JSON.relative_to(ROOT)): sha256(ROI_JSON),
            str(BACKGROUND_PATH.relative_to(ROOT)): sha256(BACKGROUND_PATH),
        },
        "display_only": True,
        "registration_or_data_changed": False,
        "events": {"pet_lt_1_5s": len(near_events), "pet_le_5s": len(all_events)},
        "counts_by_crosswalk": per_crosswalk_counts,
        "crop_xyxy_px": [x0, y0, x1, y1],
        "margin_px": MARGIN_PX,
        "kernel_sigma_px": KERNEL_SIGMA_PX,
        "shared_density_vmin": shared_cutoff,
        "shared_density_vmax": shared_max,
        "low_density_cutoff_fraction": LOW_DENSITY_CUTOFF_FRACTION,
        "font": font_name,
        "korean_font_available": has_korean,
        "output_dpi": 300,
        "files": {},
    }
    for path in sorted(OUTPUT.iterdir()):
        if path.is_file() and path.name != "summary.meta.json":
            meta["files"][path.name] = sha256(path)
    (OUTPUT / "summary.meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"output": str(OUTPUT.relative_to(ROOT)), "crop_xyxy_px": meta["crop_xyxy_px"],
                      "font": font_name, "korean_font_available": has_korean,
                      "counts": per_crosswalk_counts,
                      "density_scale": [shared_cutoff, shared_max],
                      "files": meta["files"]}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
