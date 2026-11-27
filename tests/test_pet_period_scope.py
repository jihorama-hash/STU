from __future__ import annotations

import json
import importlib.util
from pathlib import Path
import unittest

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location('pet_scope', ROOT / 'scripts/before_after/pet_scope.py')
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)
buffer_curb_edges = MODULE.buffer_curb_edges
load_pet_scope = MODULE.load_pet_scope
merge_a1_a2 = MODULE.merge_a1_a2


class PetPeriodScopeTests(unittest.TestCase):
    def test_before_ids_and_exposure_preserved(self):
        _, scope = load_pet_scope('configs/pet_scope_v1.yaml', 'before')
        self.assertEqual(list(scope['roi_ids'].values()), ['NW', 'SW', 'E'])
        self.assertEqual(scope['total_pedestrian_exposure'], 312)

    def test_after_has_two_facilities_and_no_east_roi(self):
        config, scope = load_pet_scope('configs/pet_scope_v1.yaml', 'after')
        self.assertEqual(scope['roi_ids'], {'crosswalk_southwest': 'SW', 'crosswalk_northeast': 'EN'})
        self.assertEqual(scope['total_pedestrian_exposure'], 71)
        self.assertFalse(config['comparison']['pair_facilities_between_periods'])

    def test_merge_keeps_only_outer_boundary(self):
        left = [[0, 0], [1, 0], [1, 4], [0, 4]]
        right = [[1, 0], [2, 0], [2, 4], [1, 4]]
        self.assertEqual(merge_a1_a2(left, right), [[0, 0], [2, 0], [2, 4], [0, 4]])

    def test_merge_rejects_nonadjacent_polygons(self):
        with self.assertRaises(ValueError):
            merge_a1_a2([[0, 0], [1, 0], [1, 4], [0, 4]], [[2, 0], [3, 0], [3, 4], [2, 4]])

    def test_buffer_matches_all_saved_before_polygons(self):
        data = json.loads((ROOT / 'data/calibration/jaywalk_roi_2026-11-11.json').read_text())
        count = 0
        for clip in data['clips'].values():
            for polygon in clip['polygons'].values():
                if 'buffered' not in polygon:
                    continue
                actual = buffer_curb_edges(polygon['points'], 2.0, data['scale_m_per_px']['value'])
                np.testing.assert_allclose(actual, polygon['buffered']['2.0'], atol=1e-8)
                count += 1
        self.assertEqual(count, 24)

    def test_dynamic_summary_uses_after_ids_only(self):
        spec = importlib.util.spec_from_file_location('scope_pet_test', ROOT / 'scripts/diagnostics/task009_pet_dei_v2.py')
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        _, after = load_pet_scope('configs/pet_scope_v1.yaml', 'after')
        module.CROSSWALKS = dict(after['roi_ids'])
        rows = module.summarize([], 64)
        self.assertEqual([r['crosswalk'] for r in rows], ['SW', 'EN', 'ALL'])

    def test_after_roi_is_one_sw_one_en_per_clip(self):
        path = ROOT / 'data/calibration/jaywalk_roi_after.json'
        if not path.exists():
            self.skipTest('Local draft not generated')
        data = json.loads(path.read_text())
        if data['analysis_ready']:
            self.assertEqual(data['review_status'], 'automatic_candidates_only_not_confirmed_pet')
        self.assertFalse(data['scale_m_per_px']['scale_verified'])
        self.assertEqual(len(data['clips']), 7)
        for clip in data['clips'].values():
            self.assertEqual(set(clip['polygons']), {'crosswalk_southwest', 'crosswalk_northeast'})
            self.assertEqual(clip['polygons']['crosswalk_southwest']['source_labels'], ['A1', 'A2'])
