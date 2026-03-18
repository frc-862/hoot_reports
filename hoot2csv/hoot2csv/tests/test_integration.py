"""Integration tests using the real .hoot file (skipped if not available)."""

import csv
import os
import tempfile
import unittest
from pathlib import Path

HOOT_FILE = Path(os.environ.get(
    "HOOT_TEST_FILE",
    os.path.expanduser("~/Downloads/Philly Lightning Robotics March 8 2026.hoot"),
))


@unittest.skipUnless(HOOT_FILE.is_file(), f"Test hoot file not found: {HOOT_FILE}")
class TestEndToEnd(unittest.TestCase):
    """Full pipeline: .hoot → owlet → .wpilog → CSV."""

    @classmethod
    def setUpClass(cls):
        from hoot2csv.owlet import convert_hoot_to_wpilog, find_owlet, parse_hoot_header

        cls.tmpdir = Path(tempfile.mkdtemp(prefix="hoot2csv_inttest_"))
        cls.wpilog_path = cls.tmpdir / "test.wpilog"

        # Only convert once for all tests
        header = parse_hoot_header(HOOT_FILE)
        cls.header = header

        try:
            find_owlet(compliancy=header.compliancy)
        except FileNotFoundError:
            raise unittest.SkipTest("owlet binary not found")

        convert_hoot_to_wpilog(HOOT_FILE, cls.wpilog_path)

    @classmethod
    def tearDownClass(cls):
        import shutil
        shutil.rmtree(cls.tmpdir, ignore_errors=True)

    def test_hoot_header(self):
        self.assertEqual(self.header.device_name, "Canivore")
        self.assertEqual(self.header.firmware_version, "26.0.0")
        self.assertEqual(self.header.compliancy, 19)

    def test_wpilog_produced(self):
        self.assertTrue(self.wpilog_path.is_file())
        self.assertGreater(self.wpilog_path.stat().st_size, 1000)

    def test_signals_parsed(self):
        from hoot2csv.wpilog_parser import WpilogReader

        reader = WpilogReader(self.wpilog_path)
        signals = reader.scan_signals()
        # Should find many signals
        self.assertGreater(len(signals), 100)
        # Check some expected signals exist
        names = {s.name for s in signals.values()}
        self.assertTrue(any("TalonFX-1" in n for n in names))
        self.assertTrue(any("Position" in n for n in names))

    def test_export_per_device(self):
        from hoot2csv.csv_exporter import ExportOptions, export
        from hoot2csv.wpilog_parser import WpilogReader

        output_dir = self.tmpdir / "per_device"
        reader = WpilogReader(self.wpilog_path)
        options = ExportOptions(
            output_dir=output_dir,
            mode="per_device",
            devices=["TalonFX-1"],
        )
        created = export(reader, options)

        self.assertEqual(len(created), 1)
        self.assertEqual(created[0].name, "TalonFX-1.csv")

        with open(created[0]) as f:
            rows = list(csv.reader(f))
        header = rows[0]
        self.assertIn("timestamp", header)
        self.assertIn("Position", header)
        self.assertIn("Velocity", header)
        self.assertIn("SupplyVoltage", header)
        # Should have many data rows
        self.assertGreater(len(rows), 1000)

    def test_export_per_device_filtered_signals(self):
        from hoot2csv.csv_exporter import ExportOptions, export
        from hoot2csv.wpilog_parser import WpilogReader

        output_dir = self.tmpdir / "filtered"
        reader = WpilogReader(self.wpilog_path)
        options = ExportOptions(
            output_dir=output_dir,
            mode="per_device",
            devices=["TalonFX-1"],
            signal_names=["Position", "Velocity"],
        )
        created = export(reader, options)

        with open(created[0]) as f:
            rows = list(csv.reader(f))
        header = rows[0]
        self.assertEqual(header, ["timestamp", "Position", "Velocity"])

    def test_custom_signals_exported(self):
        from hoot2csv.csv_exporter import ExportOptions, export
        from hoot2csv.wpilog_parser import WpilogReader

        output_dir = self.tmpdir / "custom"
        reader = WpilogReader(self.wpilog_path)
        options = ExportOptions(
            output_dir=output_dir,
            mode="per_device",
            signal_names=["RobotEnable", "RobotMode"],
        )
        created = export(reader, options)

        # Should have at least the custom signals file
        names = [p.name for p in created]
        self.assertIn("custom_signals.csv", names)


if __name__ == "__main__":
    unittest.main()
