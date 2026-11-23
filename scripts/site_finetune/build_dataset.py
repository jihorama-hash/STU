#!/usr/bin/env python3
"""Create the frozen TASK-009 tile dataset and 20 review overlays."""
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))
from roundabout.site_finetune_dataset import build_dataset  # noqa: E402


if __name__ == "__main__":
    result = build_dataset(
        ROOT,
        ROOT / "outputs/task009/site_finetune_dataset_final_20261112",
        ROOT / "outputs/task009/site_finetune_overlays_final_20261112",
    )
    print(f"tiles={result['tile_count']} overlays={result['overlay_count']}")
    for split, values in result["counts"].items():
        print(f"{split}: {values}")
