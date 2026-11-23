"""Read Aside calibration JSON without depending on array orientation."""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[2]


def normalize_polygon(points):
    """Return a canonical cyclic polygon order; polygon membership is unchanged."""
    xy=np.asarray(points,dtype=float)
    if xy.shape != (4,2): raise ValueError(f"Expected 4x2 ROI points, got {xy.shape}")
    center=xy.mean(axis=0)
    order=np.argsort(np.arctan2(xy[:,1]-center[1],xy[:,0]-center[0]))
    ordered=xy[order]
    area=float(np.sum(ordered[:,0]*np.roll(ordered[:,1],-1)-np.roll(ordered[:,0],-1)*ordered[:,1]))
    if area<0: ordered=ordered[::-1]
    start=min(range(4),key=lambda i:(ordered[i,1],ordered[i,0]))
    ordered=np.roll(ordered,-start,axis=0)
    return ordered.tolist()


def load_roi(path: str|Path):
    data=json.loads((ROOT/path if not Path(path).is_absolute() else Path(path)).read_text(encoding="utf-8"))
    if data.get("schema") not in {"stu_jaywalk_roi_v1","stu_jaywalk_roi_v1.0"}:
        raise ValueError(f"Unsupported ROI schema {data.get('schema')!r}")
    for clip in data["clips"].values():
        for polygon in clip["polygons"].values():
            polygon["points_normalized"] = normalize_polygon(polygon["points"])
    return data


def load_vehicle_gates(path: str|Path):
    data=json.loads((ROOT/path if not Path(path).is_absolute() else Path(path)).read_text(encoding="utf-8"))
    if data.get("schema") not in {"stu_vehicle_gate_lines_v1","stu_vehicle_gate_lines_v1.0"}:
        raise ValueError(f"Unsupported vehicle gate schema {data.get('schema')!r}")
    for clip in data["clips"].values():
        if len(clip["lines"]) != 8: raise ValueError("Expected 8 vehicle gate lines per clip")
        for line in clip["lines"].values():
            if len(line["p1"]) != 2 or len(line["p2"]) != 2 or len(line["count_direction"]) != 2:
                raise ValueError("Malformed gate segment or count direction")
    return data
