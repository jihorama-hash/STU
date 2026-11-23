#!/usr/bin/env python3
"""Run a single CUDA-only YOLO epoch and write hardware/time/loss metadata."""
from __future__ import annotations

import argparse
import csv
import json
import time
from datetime import datetime, timezone
from pathlib import Path

import torch
from ultralytics import YOLO

ROOT = Path(__file__).resolve().parents[2]


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--data", required=True)
    parser.add_argument("--weights", default="models/yolo11m.pt")
    parser.add_argument("--project", default="outputs/task009/smoke")
    parser.add_argument("--name", default="epoch1")
    parser.add_argument("--batch", type=int, default=4)
    parser.add_argument("--workers", type=int, default=2)
    args = parser.parse_args()

    if not torch.cuda.is_available():
        raise SystemExit("CUDA is unavailable; refusing to fall back to CPU")
    device = 0
    torch.cuda.set_device(device)
    torch.cuda.reset_peak_memory_stats(device)
    gpu_name = torch.cuda.get_device_name(device)
    project = Path(args.project)
    if not project.is_absolute():
        project = ROOT / project
    project = project.resolve()
    run_dir = project / args.name
    if run_dir.exists():
        raise SystemExit(f"run directory already exists; choose another --name: {run_dir}")
    run_dir.mkdir(parents=True)
    started = datetime.now(timezone.utc)
    t0 = time.perf_counter()
    metadata = {
        "task": "TASK-009", "stage": "1_epoch_smoke_test", "status": "running",
        "started_utc": started.isoformat(), "gpu_name": gpu_name, "device": device,
        "batch": args.batch, "imgsz": 1024, "epochs": 1,
        "weights": args.weights, "data": args.data,
    }
    meta_path = run_dir / "smoke_test.meta.json"
    meta_path.write_text(json.dumps(metadata, indent=2) + "\n", encoding="utf-8")
    try:
        model = YOLO(args.weights)
        result = model.train(
            data=args.data, epochs=1, imgsz=1024, batch=args.batch, device=device,
            project=str(project), name=args.name, exist_ok=True, workers=args.workers,
            cache=False, amp=True, plots=True, save=True, val=True, verbose=True,
        )
        elapsed = time.perf_counter() - t0
        result_dir = Path(result.save_dir)
        results_csv = result_dir / "results.csv"
        with results_csv.open(encoding="utf-8-sig", newline="") as stream:
            rows = list(csv.DictReader(stream))
        if not rows:
            raise RuntimeError("Ultralytics results.csv has no epoch rows")
        last = rows[-1]
        losses = {key.strip(): float(value) for key, value in last.items()
                  if "loss" in key.lower() and value not in (None, "")}
        metadata.update({
            "status": "complete", "finished_utc": datetime.now(timezone.utc).isoformat(),
            "epoch_wall_seconds": elapsed,
            "peak_vram_allocated_bytes": torch.cuda.max_memory_allocated(device),
            "peak_vram_reserved_bytes": torch.cuda.max_memory_reserved(device),
            "losses": losses, "results_csv": str(results_csv),
            "best_weights": str(result_dir / "weights/best.pt"),
            "last_weights": str(result_dir / "weights/last.pt"),
        })
        print(f"GPU: {gpu_name}")
        print(f"Batch: {args.batch}")
        print(f"Epoch 1 wall time: {elapsed:.1f} seconds")
        print(f"Peak VRAM allocated: {metadata['peak_vram_allocated_bytes'] / 1024**3:.2f} GiB")
        print(f"Peak VRAM reserved: {metadata['peak_vram_reserved_bytes'] / 1024**3:.2f} GiB")
        print(f"Losses: {losses}")
        print(f"Run directory: {result_dir}")
    except Exception as exc:
        metadata.update({"status": "failed", "finished_utc": datetime.now(timezone.utc).isoformat(),
                         "error": f"{type(exc).__name__}: {exc}"})
        raise
    finally:
        metadata["metadata_updated_utc"] = datetime.now(timezone.utc).isoformat()
        meta_path.write_text(json.dumps(metadata, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
