import csv
import tempfile
import unittest
from pathlib import Path

from scripts.site_finetune.summarize_before8_tracking import (
    collect_track_lengths,
    distribution_row,
    quantile,
)


class BeforeEightTrackingSummaryTest(unittest.TestCase):
    def test_quantile_uses_linear_interpolation(self) -> None:
        self.assertEqual(quantile([1.0, 2.0, 3.0, 4.0], 0.25), 1.75)

    def test_collects_observation_count_and_span_by_class_track(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_dir:
            path = Path(temporary_dir) / "tracks.csv"
            with path.open("w", encoding="utf-8", newline="") as stream:
                writer = csv.writer(stream)
                writer.writerow(
                    ["video_id", "frame_index", "timestamp_seconds", "track_id", "object_class"]
                )
                writer.writerow(["DJI_0481", 0, 0.0, 1, "person"])
                writer.writerow(["DJI_0481", 2, 0.0667, 1, "person"])
                writer.writerow(["DJI_0481", 4, 0.1334, 1, "person"])
                writer.writerow(["DJI_0481", 2, 0.0667, 2, "car"])

            records = collect_track_lengths(path, "DJI_0481")

        person_record = next(record for record in records if record["class_name"] == "person")
        self.assertEqual(person_record["observations"], 3)
        self.assertAlmostEqual(person_record["span_seconds"], 0.1334)

    def test_distribution_reports_track_count_and_length_percentiles(self) -> None:
        records = [
            {"observations": 1, "span_seconds": 0.0},
            {"observations": 3, "span_seconds": 0.1},
            {"observations": 5, "span_seconds": 0.2},
        ]

        row = distribution_row("DJI_0481", "person", records)

        self.assertEqual(row["track_count"], 3)
        self.assertEqual(row["observations_median"], 3.0)
        self.assertAlmostEqual(row["span_seconds_p90"], 0.18)


if __name__ == "__main__":
    unittest.main()
