"""Tests for the CSV exporter."""

import csv
import struct
import tempfile
import unittest
from pathlib import Path

from hoot2csv.csv_exporter import ExportOptions, _expand_array_columns, _parse_signal_name, export
from hoot2csv.wpilog_parser import WpilogReader

# Reuse test helpers from wpilog parser tests
from hoot2csv.tests.test_wpilog_parser import (
    _build_wpilog,
    _make_control_start,
    _make_record,
)


class TestParseSignalName(unittest.TestCase):
    def test_phoenix6_device_signal(self):
        self.assertEqual(
            _parse_signal_name("Phoenix6/TalonFX-1/Position"),
            ("TalonFX-1", "Position"),
        )

    def test_phoenix6_nested_signal(self):
        self.assertEqual(
            _parse_signal_name("Phoenix6/Pigeon2-23/AngularVelocityXWorld"),
            ("Pigeon2-23", "AngularVelocityXWorld"),
        )

    def test_custom_top_level(self):
        self.assertEqual(
            _parse_signal_name("RobotEnable"),
            ("_custom", "RobotEnable"),
        )

    def test_custom_with_slash(self):
        self.assertEqual(
            _parse_signal_name("DriveState/Pose"),
            ("_custom", "DriveState/Pose"),
        )

    def test_ds_colon_signal(self):
        self.assertEqual(
            _parse_signal_name("DS:IsDSAttached"),
            ("_custom", "DS:IsDSAttached"),
        )


class TestExpandArrayColumns(unittest.TestCase):
    def test_pose_3_elements(self):
        result = _expand_array_columns("DriveState/Pose", [1.0, 2.0, 0.5])
        self.assertEqual(result, {
            "DriveState/Pose_x": 1.0,
            "DriveState/Pose_y": 2.0,
            "DriveState/Pose_theta": 0.5,
        })

    def test_module_states_even(self):
        result = _expand_array_columns("DriveState/ModuleStates", [1.0, 0.1, 2.0, 0.2])
        self.assertEqual(result, {
            "DriveState/ModuleStates_speed0": 1.0,
            "DriveState/ModuleStates_angle0": 0.1,
            "DriveState/ModuleStates_speed1": 2.0,
            "DriveState/ModuleStates_angle1": 0.2,
        })

    def test_generic_array(self):
        result = _expand_array_columns("SomeSignal", [10.0, 20.0])
        self.assertEqual(result, {
            "SomeSignal_0": 10.0,
            "SomeSignal_1": 20.0,
        })

    def test_empty_array(self):
        self.assertEqual(_expand_array_columns("X", []), {})


def _make_test_wpilog(signals_and_data):
    """Build a wpilog with the given signal definitions and data.

    Args:
        signals_and_data: list of (entry_id, name, data_type, [(timestamp, payload_bytes)])
    """
    records = []
    for entry_id, name, data_type, data_points in signals_and_data:
        ctrl = _make_record(0, 100, _make_control_start(entry_id, name, data_type))
        records.append(ctrl)
        for ts, payload in data_points:
            records.append(_make_record(entry_id, ts, payload))
    return _build_wpilog(b"TestBot", records)


class TestExportPerDevice(unittest.TestCase):
    def setUp(self):
        self.tmpdir = Path(tempfile.mkdtemp())
        self.output_dir = self.tmpdir / "output"

    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def _write_wpilog(self, data: bytes) -> Path:
        p = self.tmpdir / "test.wpilog"
        p.write_bytes(data)
        return p

    def test_single_device_single_signal(self):
        wpilog_data = _make_test_wpilog([
            (1, "Phoenix6/TalonFX-1/Position", "double", [
                (1000, struct.pack("<d", 0.5)),
                (2000, struct.pack("<d", 1.0)),
                (3000, struct.pack("<d", 1.5)),
            ]),
        ])
        path = self._write_wpilog(wpilog_data)
        reader = WpilogReader(path)
        options = ExportOptions(output_dir=self.output_dir, mode="per_device")
        created = export(reader, options)

        self.assertEqual(len(created), 1)
        self.assertEqual(created[0].name, "TalonFX-1.csv")

        with open(created[0]) as f:
            rows = list(csv.reader(f))
        self.assertEqual(rows[0], ["timestamp", "Position"])
        self.assertEqual(len(rows), 4)  # header + 3 data rows
        self.assertAlmostEqual(float(rows[1][1]), 0.5)
        self.assertAlmostEqual(float(rows[2][1]), 1.0)
        self.assertAlmostEqual(float(rows[3][1]), 1.5)

    def test_multiple_devices(self):
        wpilog_data = _make_test_wpilog([
            (1, "Phoenix6/TalonFX-1/Position", "double", [
                (1000, struct.pack("<d", 0.5)),
            ]),
            (2, "Phoenix6/TalonFX-2/Position", "double", [
                (1000, struct.pack("<d", 1.5)),
            ]),
            (3, "RobotEnable", "boolean", [
                (1000, b"\x01"),
            ]),
        ])
        path = self._write_wpilog(wpilog_data)
        reader = WpilogReader(path)
        options = ExportOptions(output_dir=self.output_dir, mode="per_device")
        created = export(reader, options)

        names = sorted(p.name for p in created)
        self.assertEqual(names, ["TalonFX-1.csv", "TalonFX-2.csv", "custom_signals.csv"])

    def test_forward_fill(self):
        """When signals update at different times, values should forward-fill."""
        wpilog_data = _make_test_wpilog([
            (1, "Phoenix6/Dev/A", "double", [
                (1000, struct.pack("<d", 10.0)),
                (3000, struct.pack("<d", 30.0)),
            ]),
            (2, "Phoenix6/Dev/B", "double", [
                (2000, struct.pack("<d", 20.0)),
            ]),
        ])
        path = self._write_wpilog(wpilog_data)
        reader = WpilogReader(path)
        options = ExportOptions(output_dir=self.output_dir, mode="per_device")
        created = export(reader, options)

        self.assertEqual(len(created), 1)
        with open(created[0]) as f:
            rows = list(csv.reader(f))

        # Header: timestamp, A, B
        self.assertEqual(rows[0], ["timestamp", "A", "B"])
        # ts=1000: A=10.0, B="" (not yet seen)
        self.assertAlmostEqual(float(rows[1][1]), 10.0)
        self.assertEqual(rows[1][2], "")
        # ts=2000: A=10.0 (forward-filled), B=20.0
        self.assertAlmostEqual(float(rows[2][1]), 10.0)
        self.assertAlmostEqual(float(rows[2][2]), 20.0)
        # ts=3000: A=30.0, B=20.0 (forward-filled)
        self.assertAlmostEqual(float(rows[3][1]), 30.0)
        self.assertAlmostEqual(float(rows[3][2]), 20.0)

    def test_timestamp_seconds_offset(self):
        """Timestamps should be seconds offset from the first record."""
        wpilog_data = _make_test_wpilog([
            (1, "Phoenix6/Dev/V", "double", [
                (1_000_000, struct.pack("<d", 1.0)),  # 1 second
                (2_500_000, struct.pack("<d", 2.0)),  # 2.5 seconds
            ]),
        ])
        path = self._write_wpilog(wpilog_data)
        reader = WpilogReader(path)
        options = ExportOptions(output_dir=self.output_dir, mode="per_device")
        created = export(reader, options)

        with open(created[0]) as f:
            rows = list(csv.reader(f))
        self.assertAlmostEqual(float(rows[1][0]), 0.0)
        self.assertAlmostEqual(float(rows[2][0]), 1.5)

    def test_device_filter(self):
        wpilog_data = _make_test_wpilog([
            (1, "Phoenix6/TalonFX-1/Pos", "double", [(1000, struct.pack("<d", 1.0))]),
            (2, "Phoenix6/TalonFX-2/Pos", "double", [(1000, struct.pack("<d", 2.0))]),
        ])
        path = self._write_wpilog(wpilog_data)
        reader = WpilogReader(path)
        options = ExportOptions(
            output_dir=self.output_dir, mode="per_device", devices=["TalonFX-1"]
        )
        created = export(reader, options)

        self.assertEqual(len(created), 1)
        self.assertEqual(created[0].name, "TalonFX-1.csv")

    def test_signal_name_filter(self):
        wpilog_data = _make_test_wpilog([
            (1, "Phoenix6/Dev/Position", "double", [(1000, struct.pack("<d", 1.0))]),
            (2, "Phoenix6/Dev/Velocity", "double", [(1000, struct.pack("<d", 2.0))]),
            (3, "Phoenix6/Dev/Voltage", "double", [(1000, struct.pack("<d", 12.0))]),
        ])
        path = self._write_wpilog(wpilog_data)
        reader = WpilogReader(path)
        options = ExportOptions(
            output_dir=self.output_dir, mode="per_device", signal_names=["Position", "Velocity"]
        )
        created = export(reader, options)

        with open(created[0]) as f:
            rows = list(csv.reader(f))
        self.assertEqual(rows[0], ["timestamp", "Position", "Velocity"])

    def test_double_array_expansion(self):
        pose_data = struct.pack("<3d", 1.0, 2.0, 0.5)
        wpilog_data = _make_test_wpilog([
            (1, "DriveState/Pose", "double[]", [
                (1000, pose_data),
            ]),
        ])
        path = self._write_wpilog(wpilog_data)
        reader = WpilogReader(path)
        options = ExportOptions(output_dir=self.output_dir, mode="per_device")
        created = export(reader, options)

        self.assertEqual(len(created), 1)
        with open(created[0]) as f:
            rows = list(csv.reader(f))
        # Should have expanded columns (sorted alphabetically)
        header = rows[0]
        self.assertIn("DriveState/Pose_x", header)
        self.assertIn("DriveState/Pose_y", header)
        self.assertIn("DriveState/Pose_theta", header)
        # Look up values by column name
        data_row = dict(zip(header, rows[1]))
        self.assertAlmostEqual(float(data_row["DriveState/Pose_x"]), 1.0)
        self.assertAlmostEqual(float(data_row["DriveState/Pose_y"]), 2.0)
        self.assertAlmostEqual(float(data_row["DriveState/Pose_theta"]), 0.5)


class TestExportPerSignal(unittest.TestCase):
    def setUp(self):
        self.tmpdir = Path(tempfile.mkdtemp())
        self.output_dir = self.tmpdir / "output"

    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def _write_wpilog(self, data: bytes) -> Path:
        p = self.tmpdir / "test.wpilog"
        p.write_bytes(data)
        return p

    def test_creates_one_file_per_signal(self):
        wpilog_data = _make_test_wpilog([
            (1, "Phoenix6/Dev/Position", "double", [
                (1000, struct.pack("<d", 0.5)),
                (2000, struct.pack("<d", 1.0)),
            ]),
            (2, "Phoenix6/Dev/Velocity", "double", [
                (1000, struct.pack("<d", 10.0)),
            ]),
        ])
        path = self._write_wpilog(wpilog_data)
        reader = WpilogReader(path)
        options = ExportOptions(output_dir=self.output_dir, mode="per_signal")
        created = export(reader, options)

        names = sorted(p.name for p in created)
        self.assertEqual(names, ["Dev_Position.csv", "Dev_Velocity.csv"])

    def test_per_signal_content(self):
        wpilog_data = _make_test_wpilog([
            (1, "Phoenix6/Dev/V", "double", [
                (1_000_000, struct.pack("<d", 12.5)),
                (2_000_000, struct.pack("<d", 12.3)),
            ]),
        ])
        path = self._write_wpilog(wpilog_data)
        reader = WpilogReader(path)
        options = ExportOptions(output_dir=self.output_dir, mode="per_signal")
        created = export(reader, options)

        with open(created[0]) as f:
            rows = list(csv.reader(f))
        self.assertEqual(rows[0], ["timestamp", "V"])
        self.assertEqual(len(rows), 3)  # header + 2 data rows


class TestExportSingle(unittest.TestCase):
    def setUp(self):
        self.tmpdir = Path(tempfile.mkdtemp())
        self.output_dir = self.tmpdir / "output"

    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def _write_wpilog(self, data: bytes) -> Path:
        p = self.tmpdir / "test.wpilog"
        p.write_bytes(data)
        return p

    def test_single_file_all_signals(self):
        wpilog_data = _make_test_wpilog([
            (1, "Phoenix6/Dev1/Pos", "double", [(1000, struct.pack("<d", 1.0))]),
            (2, "Phoenix6/Dev2/Pos", "double", [(2000, struct.pack("<d", 2.0))]),
            (3, "RobotEnable", "boolean", [(1000, b"\x01")]),
        ])
        path = self._write_wpilog(wpilog_data)
        reader = WpilogReader(path)
        options = ExportOptions(output_dir=self.output_dir, mode="single")
        created = export(reader, options)

        self.assertEqual(len(created), 1)
        self.assertEqual(created[0].name, "all_signals.csv")

        with open(created[0]) as f:
            rows = list(csv.reader(f))
        # Should have all signal columns
        header = rows[0]
        self.assertIn("timestamp", header)
        self.assertIn("Dev1/Pos", header)
        self.assertIn("Dev2/Pos", header)
        self.assertIn("RobotEnable", header)

    def test_microsecond_timestamps(self):
        wpilog_data = _make_test_wpilog([
            (1, "Phoenix6/Dev/V", "double", [
                (1_000_000, struct.pack("<d", 1.0)),
                (2_000_000, struct.pack("<d", 2.0)),
            ]),
        ])
        path = self._write_wpilog(wpilog_data)
        reader = WpilogReader(path)
        options = ExportOptions(
            output_dir=self.output_dir, mode="per_signal", timestamp_format="microseconds"
        )
        created = export(reader, options)

        with open(created[0]) as f:
            rows = list(csv.reader(f))
        self.assertEqual(rows[1][0], "1000000")
        self.assertEqual(rows[2][0], "2000000")


class TestExportEmptyData(unittest.TestCase):
    def setUp(self):
        self.tmpdir = Path(tempfile.mkdtemp())
        self.output_dir = self.tmpdir / "output"

    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def test_no_data_records(self):
        """Signal defined but no data → no CSV created."""
        ctrl = _make_record(0, 100, _make_control_start(1, "Phoenix6/Dev/V", "double"))
        data = _build_wpilog(b"", [ctrl])
        p = self.tmpdir / "test.wpilog"
        p.write_bytes(data)

        reader = WpilogReader(p)
        options = ExportOptions(output_dir=self.output_dir, mode="per_device")
        created = export(reader, options)
        self.assertEqual(len(created), 0)

    def test_empty_wpilog(self):
        data = _build_wpilog(b"", [])
        p = self.tmpdir / "test.wpilog"
        p.write_bytes(data)

        reader = WpilogReader(p)
        options = ExportOptions(output_dir=self.output_dir, mode="per_device")
        created = export(reader, options)
        self.assertEqual(len(created), 0)


if __name__ == "__main__":
    unittest.main()
