"""Tests for the WPILOG parser."""

import struct
import tempfile
import unittest
from pathlib import Path

from hoot2csv.wpilog_parser import (
    CONTROL_START,
    DataRecord,
    SignalDef,
    WpilogReader,
    decode_value,
)


def _build_wpilog(extra_header: bytes, records: list[bytes]) -> bytes:
    """Build a minimal WPILOG file from raw record bytes."""
    buf = bytearray()
    buf.extend(b"WPILOG")
    buf.extend(struct.pack("<H", 0x0100))  # version 1.0
    buf.extend(struct.pack("<I", len(extra_header)))
    buf.extend(extra_header)
    for rec in records:
        buf.extend(rec)
    return bytes(buf)


def _make_record(entry_id: int, timestamp: int, payload: bytes) -> bytes:
    """Build a single WPILOG record with minimal field sizes."""
    # Determine minimum byte sizes needed
    def _byte_len(val: int, max_bytes: int) -> int:
        if val == 0:
            return 1
        for n in range(1, max_bytes + 1):
            if val < (1 << (8 * n)):
                return n
        return max_bytes

    eid_len = _byte_len(entry_id, 4)
    ps_len = _byte_len(len(payload), 4)
    ts_len = _byte_len(timestamp, 8)

    hdr = (eid_len - 1) | ((ps_len - 1) << 2) | ((ts_len - 1) << 4)

    buf = bytearray()
    buf.append(hdr)
    buf.extend(entry_id.to_bytes(eid_len, "little"))
    buf.extend(len(payload).to_bytes(ps_len, "little"))
    buf.extend(timestamp.to_bytes(ts_len, "little"))
    buf.extend(payload)
    return bytes(buf)


def _make_control_start(entry_id: int, name: str, data_type: str, metadata: str = "{}") -> bytes:
    """Build a control start payload (for entry_id=0 records)."""
    payload = bytearray()
    payload.append(CONTROL_START)
    payload.extend(struct.pack("<I", entry_id))
    name_b = name.encode("utf-8")
    payload.extend(struct.pack("<I", len(name_b)))
    payload.extend(name_b)
    type_b = data_type.encode("utf-8")
    payload.extend(struct.pack("<I", len(type_b)))
    payload.extend(type_b)
    meta_b = metadata.encode("utf-8")
    payload.extend(struct.pack("<I", len(meta_b)))
    payload.extend(meta_b)
    return bytes(payload)


class TestDecodeValue(unittest.TestCase):
    def test_boolean_true(self):
        self.assertTrue(decode_value(b"\x01", "boolean"))

    def test_boolean_false(self):
        self.assertFalse(decode_value(b"\x00", "boolean"))

    def test_boolean_short_payload(self):
        self.assertIsNone(decode_value(b"", "boolean"))

    def test_double(self):
        payload = struct.pack("<d", 3.14159)
        self.assertAlmostEqual(decode_value(payload, "double"), 3.14159)

    def test_double_zero(self):
        payload = struct.pack("<d", 0.0)
        self.assertEqual(decode_value(payload, "double"), 0.0)

    def test_double_negative(self):
        payload = struct.pack("<d", -12.875)
        self.assertAlmostEqual(decode_value(payload, "double"), -12.875)

    def test_double_short_payload(self):
        self.assertIsNone(decode_value(b"\x00\x00\x00", "double"))

    def test_int64(self):
        payload = struct.pack("<q", -42)
        self.assertEqual(decode_value(payload, "int64"), -42)

    def test_int64_short_payload(self):
        self.assertIsNone(decode_value(b"\x00", "int64"))

    def test_float(self):
        payload = struct.pack("<f", 1.5)
        self.assertAlmostEqual(decode_value(payload, "float"), 1.5, places=5)

    def test_string(self):
        self.assertEqual(decode_value(b"hello", "string"), "hello")

    def test_string_empty(self):
        self.assertEqual(decode_value(b"", "string"), "")

    def test_double_array(self):
        payload = struct.pack("<3d", 1.0, 2.0, 3.0)
        result = decode_value(payload, "double[]")
        self.assertEqual(result, [1.0, 2.0, 3.0])

    def test_double_array_empty(self):
        self.assertEqual(decode_value(b"", "double[]"), [])

    def test_int64_array(self):
        payload = struct.pack("<2q", 100, -200)
        self.assertEqual(decode_value(payload, "int64[]"), [100, -200])

    def test_boolean_array(self):
        self.assertEqual(decode_value(b"\x01\x00\x01", "boolean[]"), [True, False, True])

    def test_string_array(self):
        # Build: len("hi")=2, "hi", len("bye")=3, "bye"
        payload = struct.pack("<I", 2) + b"hi" + struct.pack("<I", 3) + b"bye"
        self.assertEqual(decode_value(payload, "string[]"), ["hi", "bye"])

    def test_unknown_type_returns_hex(self):
        result = decode_value(b"\xab\xcd", "raw")
        self.assertEqual(result, "abcd")


class TestWpilogReader(unittest.TestCase):
    def _write_temp(self, data: bytes) -> Path:
        f = tempfile.NamedTemporaryFile(suffix=".wpilog", delete=False)
        f.write(data)
        f.close()
        return Path(f.name)

    def test_header_parsing(self):
        data = _build_wpilog(b"TestBot", [])
        path = self._write_temp(data)
        reader = WpilogReader(path)
        self.assertEqual(reader.header.version_major, 1)
        self.assertEqual(reader.header.version_minor, 0)
        self.assertEqual(reader.header.extra_header, "TestBot")
        path.unlink()

    def test_bad_magic_raises(self):
        data = b"NOTLOG" + b"\x00" * 20
        path = self._write_temp(data)
        reader = WpilogReader(path)
        with self.assertRaises(ValueError):
            _ = reader.header
        path.unlink()

    def test_signal_definitions(self):
        ctrl_payload = _make_control_start(1, "Phoenix6/TalonFX-1/Position", "double")
        ctrl_record = _make_record(0, 1000, ctrl_payload)
        data = _build_wpilog(b"", [ctrl_record])
        path = self._write_temp(data)

        reader = WpilogReader(path)
        records = list(reader.records())
        self.assertEqual(len(records), 0)  # control records are not yielded
        self.assertIn(1, reader.signals)
        self.assertEqual(reader.signals[1].name, "Phoenix6/TalonFX-1/Position")
        self.assertEqual(reader.signals[1].data_type, "double")
        path.unlink()

    def test_data_records(self):
        # Define signal
        ctrl = _make_record(0, 1000, _make_control_start(1, "Voltage", "double"))
        # Add data points
        d1 = _make_record(1, 2000, struct.pack("<d", 12.5))
        d2 = _make_record(1, 3000, struct.pack("<d", 12.3))
        d3 = _make_record(1, 4000, struct.pack("<d", 12.1))

        data = _build_wpilog(b"", [ctrl, d1, d2, d3])
        path = self._write_temp(data)

        reader = WpilogReader(path)
        records = list(reader.records())
        self.assertEqual(len(records), 3)
        self.assertEqual(records[0].entry_id, 1)
        self.assertEqual(records[0].timestamp_us, 2000)
        self.assertAlmostEqual(
            struct.unpack("<d", records[0].payload)[0], 12.5
        )
        path.unlink()

    def test_multiple_signals(self):
        ctrl1 = _make_record(0, 100, _make_control_start(1, "Position", "double"))
        ctrl2 = _make_record(0, 100, _make_control_start(2, "Enable", "boolean"))
        d1 = _make_record(1, 200, struct.pack("<d", 1.5))
        d2 = _make_record(2, 200, b"\x01")
        d3 = _make_record(1, 300, struct.pack("<d", 2.5))
        d4 = _make_record(2, 300, b"\x00")

        data = _build_wpilog(b"", [ctrl1, ctrl2, d1, d2, d3, d4])
        path = self._write_temp(data)

        reader = WpilogReader(path)
        records = list(reader.records())
        self.assertEqual(len(records), 4)
        self.assertEqual(len(reader.signals), 2)

        # Check signal 1 data
        sig1_records = [r for r in records if r.entry_id == 1]
        self.assertEqual(len(sig1_records), 2)
        self.assertAlmostEqual(decode_value(sig1_records[0].payload, "double"), 1.5)
        self.assertAlmostEqual(decode_value(sig1_records[1].payload, "double"), 2.5)

        # Check signal 2 data
        sig2_records = [r for r in records if r.entry_id == 2]
        self.assertEqual(len(sig2_records), 2)
        self.assertTrue(decode_value(sig2_records[0].payload, "boolean"))
        self.assertFalse(decode_value(sig2_records[1].payload, "boolean"))
        path.unlink()

    def test_truncated_record_stops_gracefully(self):
        ctrl = _make_record(0, 100, _make_control_start(1, "V", "double"))
        d1 = _make_record(1, 200, struct.pack("<d", 5.0))
        full = _build_wpilog(b"", [ctrl, d1])
        # Truncate the file mid-record
        truncated = full + b"\x20\x01\x08"  # partial record header
        path = self._write_temp(truncated)

        reader = WpilogReader(path)
        records = list(reader.records())
        self.assertEqual(len(records), 1)  # only the complete record
        path.unlink()

    def test_scan_signals(self):
        ctrl1 = _make_record(0, 100, _make_control_start(1, "A", "double"))
        ctrl2 = _make_record(0, 100, _make_control_start(2, "B", "boolean"))
        ctrl3 = _make_record(0, 100, _make_control_start(3, "C", "string"))
        d1 = _make_record(1, 200, struct.pack("<d", 0.0))

        data = _build_wpilog(b"", [ctrl1, ctrl2, ctrl3, d1])
        path = self._write_temp(data)

        reader = WpilogReader(path)
        signals = reader.scan_signals()
        self.assertEqual(len(signals), 3)
        self.assertEqual(signals[1].name, "A")
        self.assertEqual(signals[2].name, "B")
        self.assertEqual(signals[3].name, "C")
        path.unlink()

    def test_empty_file_no_records(self):
        data = _build_wpilog(b"", [])
        path = self._write_temp(data)
        reader = WpilogReader(path)
        records = list(reader.records())
        self.assertEqual(len(records), 0)
        path.unlink()

    def test_large_entry_ids(self):
        """Test with entry IDs that require multi-byte encoding."""
        ctrl = _make_record(0, 100, _make_control_start(300, "BigID", "double"))
        d1 = _make_record(300, 200, struct.pack("<d", 99.9))

        data = _build_wpilog(b"", [ctrl, d1])
        path = self._write_temp(data)

        reader = WpilogReader(path)
        records = list(reader.records())
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0].entry_id, 300)
        self.assertIn(300, reader.signals)
        path.unlink()

    def test_large_timestamp(self):
        """Test with a large timestamp value (microseconds since epoch)."""
        big_ts = 1773282300332763  # real value from the test file
        ctrl = _make_record(0, big_ts, _make_control_start(1, "Sig", "double"))
        d1 = _make_record(1, big_ts + 1000, struct.pack("<d", 1.0))

        data = _build_wpilog(b"", [ctrl, d1])
        path = self._write_temp(data)

        reader = WpilogReader(path)
        records = list(reader.records())
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0].timestamp_us, big_ts + 1000)
        path.unlink()


if __name__ == "__main__":
    unittest.main()
