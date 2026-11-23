#!/usr/bin/env python3
"""Validate the COCO YOLO11m weights on the fixed TASK-009 validation split."""
from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path

import torch
import yaml
from ultralytics import YOLO

ROOT = Path(__file__).resolve().parents[2]


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--data", default="outputs/task009/site_finetune_dataset_final_20261112/dataset.yaml")
    parser.add_argument("--weights", default="models/yolo11m.pt")
    parser.add_argument("--project", default="outputs/task009/baseline_val_20261112")
    parser.add_argument("--name", default="coco_yolo11m")
    args = parser.parse_args()

    if not torch.cuda.is_available():
        raise SystemExit("CUDA is unavailable; refusing to fall back to CPU")
    device = 0
    torch.cuda.set_device(device)
    gpu_name = torch.cuda.get_device_name(device)
    data = Path(args.data)
    if not data.is_absolute():
        data = ROOT / data
    weights = Path(args.weights)
    if not weights.is_absolute():
        weights = ROOT / weights
    project = Path(args.project)
    if not project.is_absolute():
        project = ROOT / project
    data, weights, project = data.resolve(), weights.resolve(), project.resolve()
    run_dir = project / args.name
    if run_dir.exists():
        raise SystemExit(f"run directory already exists; choose another --name: {run_dir}")
    manifest_path = data.parent / "manifest.json"
    names = yaml.safe_load(data.read_text(encoding="utf-8"))["names"]
    names = {int(k): v for k, v in names.items()}
    git_head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, check=True,
                              capture_output=True, text=True).stdout.strip()
    started = datetime.now(timezone.utc)
    timer = time.perf_counter()
    model = YOLO(str(weights))
    metrics = model.val(
        data=str(data), imgsz=1024, device=device, project=str(project),
        name=args.name, exist_ok=False, plots=True, verbose=True,
    )
    elapsed = time.perf_counter() - timer
    box = metrics.box
    class_ids = [int(x) for x in box.ap_class_index]
    per_class = {}
    for class_id in (0, 2):
        if class_id in class_ids:
            values = box.class_result(class_ids.index(class_id))
            per_class[names[class_id]] = {
                "class_id": class_id, "precision": float(values[0]),
                "recall": float(values[1]), "mAP50": float(values[2]),
                "mAP50_95": float(values[3]),
            }
        else:
            per_class[names[class_id]] = {"class_id": class_id, "status": "no_validation_instances"}
    result = {
        "task": "TASK-009", "stage": "pretraining_baseline_validation",
        "status": "complete", "started_utc": started.isoformat(),
        "finished_utc": datetime.now(timezone.utc).isoformat(),
        "gpu_name": gpu_name, "device": device, "imgsz": 1024,
        "weights": str(weights), "weights_sha256": sha256(weights),
        "dataset_yaml": str(data), "dataset_manifest": str(manifest_path),
        "dataset_manifest_sha256": sha256(manifest_path), "git_head": git_head,
        "wall_seconds": elapsed,
        "validation_metrics": {
            "precision": float(box.mp), "recall": float(box.mr),
            "mAP50": float(box.map50), "mAP50_95": float(box.map),
        },
        "class_metrics": per_class,
        "validation_split": "val (same frozen 15-frame TASK-009 validation set)",
    }
    run_dir.mkdir(parents=True, exist_ok=True)
    out = run_dir / "baseline_val.meta.json"
    out.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"GPU: {gpu_name}")
    print(f"Validation metrics: {result['validation_metrics']}")
    print(f"Person metrics: {per_class['person']}")
    print(f"Car metrics: {per_class['car']}")
    print(f"Metadata: {out}")
    print(f"Run directory: {run_dir}")


if __name__ == "__main__":
    main()
