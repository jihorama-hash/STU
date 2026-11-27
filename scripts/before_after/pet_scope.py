"""시기별 PET ROI 식별자와 교차로 전체 비교 범위를 읽는다."""

from __future__ import annotations

import hashlib
from pathlib import Path

import numpy as np
import yaml


ROOT = Path(__file__).resolve().parents[2]
DEFAULT_SCOPE = 'configs/pet_scope_v1.yaml'


def load_pet_scope(path: str | Path, period: str) -> tuple[dict, dict]:
    source = Path(path)
    if not source.is_absolute():
        source = ROOT / source
    config = yaml.safe_load(source.read_text(encoding='utf-8'))
    if config.get('schema') != 'stu_pet_period_scope_v1':
        raise ValueError('Unsupported PET scope schema')
    base = ROOT / config['base_config']
    if hashlib.sha256(base.read_bytes()).hexdigest() != config['base_config_sha256']:
        raise ValueError('Frozen base configuration SHA-256 mismatch')
    scope = config['periods'][period]
    ids = scope['roi_ids']
    if not ids or len(set(ids.values())) != len(ids):
        raise ValueError('PET ROI IDs must be nonempty and unique within period')
    if set(scope['manual_pedestrian_exposure']) != set(ids.values()):
        raise ValueError('Exposure and ROI IDs disagree')
    if sum(scope['manual_pedestrian_exposure'].values()) != scope['total_pedestrian_exposure']:
        raise ValueError('Total pedestrian exposure mismatch')
    return config, scope


def merge_a1_a2(a1, a2) -> list[list[float]]:
    """공유하는 경계 2점을 검증하고 단일 외곽 사각형으로 합친다."""
    left, right = np.asarray(a1, dtype=float), np.asarray(a2, dtype=float)
    if left.shape != (4, 2) or right.shape != (4, 2):
        raise ValueError('A1/A2 must be quadrilaterals')
    if not (np.allclose(left[1], right[0]) and np.allclose(left[2], right[3])):
        raise ValueError('A1/A2 shared boundary is inconsistent')
    return [left[0].tolist(), right[1].tolist(), right[2].tolist(), left[3].tolist()]


def buffer_curb_edges(points, buffer_m: float, scale_m_per_px: float) -> list[list[float]]:
    """개선 전과 동일하게 P1-P2, P4-P3 선분 양 끝을 확장한다."""
    if buffer_m < 0 or scale_m_per_px <= 0:
        raise ValueError('Buffer and scale must be positive')
    xy = np.asarray(points, dtype=float).copy()
    if xy.shape != (4, 2):
        raise ValueError('Expected quadrilateral')
    extension = buffer_m / scale_m_per_px
    for start, end in ((0, 1), (3, 2)):
        direction = xy[end] - xy[start]
        length = float(np.linalg.norm(direction))
        if length <= 0:
            raise ValueError('Zero-length curb edge')
        direction /= length
        xy[start] -= direction * extension
        xy[end] += direction * extension
    return xy.tolist()
