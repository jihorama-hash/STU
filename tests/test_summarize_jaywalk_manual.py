import csv
import tempfile
import unittest
from pathlib import Path

from scripts.site_finetune.summarize_jaywalk_manual import (
    aggregate_events,
    read_events,
)


class ManualJaywalkSummaryTest(unittest.TestCase):
    def test_aggregates_clip_and_crosswalk_shares(self) -> None:
        events = [
            {
                "clip_id": "DJI_0481",
                "event_id": "J1",
                "event_type": "jaywalking",
                "crosswalk_id": "NW",
                "x": 100.0,
                "y": 200.0,
            },
            {
                "clip_id": "DJI_0481",
                "event_id": "C1",
                "event_type": "crosswalk",
                "crosswalk_id": "NW",
                "x": 200.0,
                "y": 300.0,
            },
        ]

        clip_rows, crosswalk_rows = aggregate_events(events)

        self.assertEqual(clip_rows[0]["jaywalking_events"], 1)
        self.assertEqual(clip_rows[0]["jaywalking_share_pct"], 50.0)
        nw_row = next(
            row
            for row in crosswalk_rows
            if row["clip_id"] == "DJI_0481" and row["crosswalk_id"] == "NW"
        )
        self.assertEqual(nw_row["jaywalking_events"], 1)
        self.assertEqual(nw_row["share_of_clip_jaywalking_pct"], 100.0)

    def test_reads_required_manual_input_columns(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_dir:
            input_path = Path(temporary_dir) / "manual.csv"
            with input_path.open("w", encoding="utf-8", newline="") as stream:
                writer = csv.writer(stream)
                writer.writerow(
                    [
                        "clip_id",
                        "event_id",
                        "event_type",
                        "crosswalk_id",
                        "location_x_px",
                        "location_y_px",
                    ]
                )
                writer.writerow(["DJI_0482", "J1", "jaywalking", "E", 1200, 800])

            events = read_events(input_path)

        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["crosswalk_id"], "E")
        self.assertEqual(events[0]["x"], 1200.0)

    def test_rejects_duplicate_event_ids_per_clip(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_dir:
            input_path = Path(temporary_dir) / "manual.csv"
            with input_path.open("w", encoding="utf-8", newline="") as stream:
                writer = csv.writer(stream)
                writer.writerow(
                    [
                        "clip_id",
                        "event_id",
                        "event_type",
                        "crosswalk_id",
                        "location_x_px",
                        "location_y_px",
                    ]
                )
                writer.writerow(["DJI_0482", "J1", "jaywalking", "E", 1200, 800])
                writer.writerow(["DJI_0482", "J1", "jaywalking", "E", 1202, 802])

            with self.assertRaisesRegex(ValueError, "duplicate event_id"):
                read_events(input_path)


if __name__ == "__main__":
    unittest.main()
