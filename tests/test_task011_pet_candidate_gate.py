from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import tempfile
import unittest

import numpy as np


ROOT = Path(__file__).resolve().parents[1]


def load(name, filename):
    spec = importlib.util.spec_from_file_location(name, ROOT / 'scripts/diagnostics' / filename)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class PetCandidateGateTests(unittest.TestCase):
    def test_filter_selects_resumed_attempt_and_preserves_default(self):
        module = load('filter_attempt_map', 'task009_filter_and_volume.py')
        run_root = ROOT / 'outputs/task011/runs/after/raw_tracks'
        selected = module.resolve_track_attempt(run_root, 'DJI_0603',
                    {'DJI_0603': 'outputs/task011/runs/after/raw_tracks/DJI_0603/attempt_002'})
        self.assertEqual(selected, run_root / 'DJI_0603/attempt_002')
        self.assertEqual(module.resolve_track_attempt(run_root, 'DJI_0602', {}),
                         run_root / 'DJI_0602/attempt_001')

    def test_filter_rejects_attempt_outside_run_root(self):
        module = load('filter_attempt_map_escape', 'task009_filter_and_volume.py')
        with self.assertRaises(ValueError):
            module.resolve_track_attempt(ROOT / 'outputs/task011/runs/after/raw_tracks',
                                          'DJI_0603', {'DJI_0603': 'outputs/task009/attempt_001'})

    def test_queue_and_incomplete_clip_are_not_complete(self):
        module = load('candidate_gate_1', 'task011_run_after_pet_candidates.py')
        with tempfile.TemporaryDirectory() as directory:
            clip = Path(directory)
            self.assertEqual(module.tracking_state(clip), ('queued', None))
            (clip / 'attempt_001').mkdir()
            self.assertEqual(module.tracking_state(clip), ('running', None))

    def test_tracking_traceback_stops_gate(self):
        module = load('candidate_gate_2', 'task011_run_after_pet_candidates.py')
        with tempfile.TemporaryDirectory() as directory:
            attempt = Path(directory) / 'attempt_001'
            attempt.mkdir()
            (attempt / 'console.log').write_text('Traceback (most recent call last):\nfailed')
            with self.assertRaises(RuntimeError):
                module.tracking_state(Path(directory))

    def test_interrupted_attempt_is_skipped_in_favor_of_resumed_attempt(self):
        module = load('candidate_gate_resume', 'task011_run_after_pet_candidates.py')
        with tempfile.TemporaryDirectory() as directory:
            clip = Path(directory)
            old = clip / 'attempt_001'
            old.mkdir()
            (old / 'interrupted.json').write_text('{"status":"interrupted"}')
            (old / 'console.log').write_text('Traceback (most recent call last): old failure')
            new = clip / 'attempt_002'
            new.mkdir()
            (new / '.complete').write_text('verified')
            self.assertEqual(module.tracking_state(clip), ('complete', new))

    def test_revision_transfers_reference_boundary(self):
        module = load('refine_roi_test', 'task011_refine_after_pet_roi.py')
        reference = [[0, 0], [100, 0], [100, 200], [0, 200]]
        target = [[10, 5], [210, 5], [210, 405], [10, 405]]
        actual = module.refine_right_edge(reference, target, right_x=75)
        np.testing.assert_allclose(actual, [[10, 5], [160, 5], [160, 405], [10, 405]])

    def test_saved_sw_geometry_unchanged_and_en_revised(self):
        old_path = ROOT / 'outputs/task011/pet_candidates_20261126_01/before/data/calibration/jaywalk_roi_after.json'
        if not old_path.exists():
            self.skipTest('Local revision checkpoint unavailable')
        old = json.loads(old_path.read_text())
        new = json.loads((ROOT / 'data/calibration/jaywalk_roi_after.json').read_text())
        for cid in new['clips']:
            self.assertEqual(old['clips'][cid]['polygons']['crosswalk_southwest'],
                             new['clips'][cid]['polygons']['crosswalk_southwest'])
        en = new['clips']['DJI_0602']['polygons']['crosswalk_northeast']['points']
        self.assertAlmostEqual(en[1][0], 3035.0)
        self.assertAlmostEqual(en[2][0], 3035.0)
        self.assertFalse(new['scale_m_per_px']['scale_verified'])
