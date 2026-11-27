from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import tempfile
import unittest


SCRIPT = Path(__file__).resolve().parents[1] / 'scripts/diagnostics/task011_after_tracking.py'
SPEC = importlib.util.spec_from_file_location('task011_after_tracking', SCRIPT)
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


class TrackingCompletionTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.attempt = Path(self.temp.name)
        self.hashes = {'video_sha256': 'video_a', 'weights_sha256': 'model_a'}
        self.settings = {'frame_step': 2, 'confidence': 0.15}
        self.meta = {**self.hashes, 'settings': dict(self.settings), 'processed_frames': 10}
        (self.attempt / 'summary.json').write_text(json.dumps({'processed_frames': 10, 'track_rows': 2}))
        (self.attempt / 'tracks.csv').write_text('frame_index\n0\n2\n')
        self.save_meta()

    def save_meta(self):
        (self.attempt / 'meta.json').write_text(json.dumps(self.meta))

    def valid(self):
        return MODULE.validated(self.attempt, self.hashes, self.settings, 10)

    def test_finished_output_reused_without_marker(self):
        self.assertTrue(self.valid())

    def test_other_model_or_video_rejected(self):
        for key in self.hashes:
            with self.subTest(key=key):
                original = self.meta[key]
                self.meta[key] = 'other'
                self.save_meta()
                self.assertFalse(self.valid())
                self.meta[key] = original

    def test_other_settings_rejected(self):
        self.meta['settings']['confidence'] = 0.2
        self.save_meta()
        self.assertFalse(self.valid())

    def test_truncated_clip_rejected(self):
        self.meta['processed_frames'] = 9
        self.save_meta()
        self.assertFalse(self.valid())

    def test_truncated_csv_rejected(self):
        (self.attempt / 'tracks.csv').write_text('frame_index\n0\n')
        self.assertFalse(self.valid())

    def test_wrong_frame_grid_rejected(self):
        (self.attempt / 'tracks.csv').write_text('frame_index\n0\n1\n')
        self.assertFalse(self.valid())
