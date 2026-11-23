#!/usr/bin/env python3
"""Run approved TASK-009 training and write reproducibility metadata."""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path

import torch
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
    parser.add_argument("--project", default="outputs/task009/train_20261112")
    parser.add_argument("--name", default="site_finetune_r01_v1")
    parser.add_argument("--epochs", type=int, default=50)
    parser.add_argument("--batch", type=int, default=8)
    parser.add_argument("--patience", type=int, default=10)
    parser.add_argument("--close-mosaic", type=int, default=5)
    parser.add_argument("--workers", type=int, default=2)
    args = parser.parse_args()

    if not torch.cuda.is_available():
        raise SystemExit("CUDA is unavailable; refusing to fall back to CPU")
    device = 0
    torch.cuda.set_device(device)
    torch.cuda.reset_peak_memory_stats(device)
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
    project = project.resolve()
    data, weights = data.resolve(), weights.resolve()
    run_dir = project / args.name
    if run_dir.exists():
        raise SystemExit(f"run directory already exists; choose another --name: {run_dir}")

    manifest_path = data.parent / "manifest.json"
    manifest_hash = sha256(manifest_path)
    git_head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, check=True,
                              capture_output=True, text=True).stdout.strip()
    run_dir.mkdir(parents=True)
    meta_path = run_dir / "training.meta.json"
    epoch_started: float | None = None
    epoch_times: list[dict[str, float | int]] = []
    started_utc = datetime.now(timezone.utc)
    total_started = time.perf_counter()
    meta: dict = {
        "task": "TASK-009", "stage": "main_training", "status": "running",
        "started_utc": started_utc.isoformat(), "gpu_name": gpu_name,
        "device": device, "batch": args.batch, "imgsz": 1024,
        "requested_epochs": args.epochs, "patience": args.patience,
        "close_mosaic": args.close_mosaic, "warmup_epochs": 1.0,
        "dataset_yaml": str(data), "dataset_manifest": str(manifest_path),
        "dataset_manifest_sha256": manifest_hash, "weights_initial": str(weights),
        "git_head": git_head, "project": str(project), "run_dir": str(run_dir),
    }

    def on_epoch_start(trainer) -> None:
        nonlocal epoch_started
        epoch_started = time.perf_counter()

    def on_fit_epoch_end(trainer) -> None:
        nonlocal epoch_started
        if epoch_started is not None:
            epoch_times.append({"epoch": int(trainer.epoch) + 1,
                                "wall_seconds": time.perf_counter() - epoch_started})
            epoch_started = None

    def update_meta(status: str, error: str | None = None) -> None:
        meta.update({
            "status": status,
            "finished_utc": datetime.now(timezone.utc).isoformat(),
            "total_wall_seconds": time.perf_counter() - total_started,
            "epoch_times": epoch_times,
            "peak_vram_allocated_bytes": torch.cuda.max_memory_allocated(device),
            "peak_vram_reserved_bytes": torch.cuda.max_memory_reserved(device),
            "error": error,
        })
        results_csv = run_dir / "results.csv"
        rows = []
        if results_csv.exists():
            with results_csv.open(encoding="utf-8-sig", newline="") as stream:
                rows = list(csv.DictReader(stream))
        meta["actual_end_epoch"] = len(rows)
        if rows:
            last = rows[-1]
            meta["last_epoch_validation_metrics"] = {
                "precision": float(last["metrics/precision(B)"]),
                "recall": float(last["metrics/recall(B)"]),
                "mAP50": float(last["metrics/mAP50(B)"]),
                "mAP50_95": float(last["metrics/mAP50-95(B)"]),
            }
            best_row = max(rows, key=lambda row: float(row["metrics/mAP50-95(B)"]))
            meta["best_epoch_by_val_mAP50_95"] = int(float(best_row["epoch"]))
            meta["best_epoch_validation_metrics"] = {
                "precision": float(best_row["metrics/precision(B)"]),
                "recall": float(best_row["metrics/recall(B)"]),
                "mAP50": float(best_row["metrics/mAP50(B)"]),
                "mAP50_95": float(best_row["metrics/mAP50-95(B)"]),
            }
        best_path, last_path = run_dir / "weights/best.pt", run_dir / "weights/last.pt"
        if best_path.is_file():
            meta["best_weights_sha256"] = sha256(best_path)
        if last_path.is_file():
            meta["last_weights_sha256"] = sha256(last_path)
        meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    try:
        model = YOLO(str(weights))
        model.add_callback("on_train_epoch_start", on_epoch_start)
        model.add_callback("on_fit_epoch_end", on_fit_epoch_end)
        model.train(
            data=str(data), epochs=args.epochs, imgsz=1024, batch=args.batch,
            device=device, project=str(project), name=args.name, exist_ok=True,
            workers=args.workers, cache=False, amp=True, plots=True, save=True, val=True,
            patience=args.patience, warmup_epochs=1.0, mosaic=0.5,
            close_mosaic=args.close_mosaic, mixup=0.0, copy_paste=0.0,
            degrees=0.0, translate=0.1, scale=0.3, fliplr=0.5,
            flipud=0.0, hsv_h=0.015, hsv_s=0.7, hsv_v=0.4,
        )
        update_meta("complete")
        print(f"Run directory: {run_dir}")
        print(f"Actual end epoch: {meta['actual_end_epoch']}")
        print(f"Best epoch by validation mAP50-95: {meta.get('best_epoch_by_val_mAP50_95')}")
        print(f"Epoch times: {epoch_times}")
        print(f"Peak VRAM allocated: {meta['peak_vram_allocated_bytes'] / 1024**3:.2f} GiB")
    except Exception as exc:
        update_meta("failed", f"{type(exc).__name__}: {exc}")
        raise


if __name__ == "__main__":
    main()
