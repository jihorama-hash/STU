from __future__ import annotations

import unittest
import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "task009_crossing_baseline", ROOT / "scripts/diagnostics/46_task009_crossing_baseline.py"
)
assert SPEC is not None and SPEC.loader is not None
crossing = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(crossing)


class Task009CrossingScoreManifestTests(unittest.TestCase):
    def test_hash_manifest_requires_paths_not_shadowed_meta_payload(self) -> None:
        config = crossing.ROOT / "configs/evaluation_detection_v2.yaml"
        hashes = crossing.input_file_hashes([config])
        self.assertEqual(set(hashes), {"configs/evaluation_detection_v2.yaml"})
        self.assertEqual(len(hashes["configs/evaluation_detection_v2.yaml"]), 64)

        # Regression for passing the loaded metadata dict where its sidecar Path belongs.
        with self.assertRaisesRegex(TypeError, "pathlib.Path"):
            crossing.input_file_hashes([config, {"evaluation_run_id": "test"}])


if __name__ == "__main__":
    unittest.main()
