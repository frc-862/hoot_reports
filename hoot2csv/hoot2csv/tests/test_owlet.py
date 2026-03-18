"""Tests for the owlet wrapper."""

import struct
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from hoot2csv.owlet import HootHeader, find_owlet, parse_hoot_header


def _make_hoot_header(
    device_name: str = "CANivore",
    version: str = "26.0.0",
    compliancy: int = 19,
    timestamp: int = 1773003001,
) -> bytes:
    """Build a minimal 80-byte .hoot header."""
    buf = bytearray(80)
    name_bytes = device_name.encode("ascii")[:64]
    buf[0 : len(name_bytes)] = name_bytes
    ver_bytes = version.encode("ascii")[:6]
    buf[64 : 64 + len(ver_bytes)] = ver_bytes
    buf[70] = compliancy
    buf[71] = 1  # unknown byte
    struct.pack_into("<I", buf, 72, timestamp)
    return bytes(buf)


class TestParseHootHeader(unittest.TestCase):
    def test_basic_header(self):
        data = _make_hoot_header()
        f = tempfile.NamedTemporaryFile(suffix=".hoot", delete=False)
        f.write(data)
        f.close()

        header = parse_hoot_header(f.name)
        self.assertEqual(header.device_name, "CANivore")
        self.assertEqual(header.firmware_version, "26.0.0")
        self.assertEqual(header.compliancy, 19)
        self.assertEqual(header.start_timestamp, 1773003001)
        Path(f.name).unlink()

    def test_different_device(self):
        data = _make_hoot_header(device_name="rio", version="25.4.1", compliancy=13)
        f = tempfile.NamedTemporaryFile(suffix=".hoot", delete=False)
        f.write(data)
        f.close()

        header = parse_hoot_header(f.name)
        self.assertEqual(header.device_name, "rio")
        self.assertEqual(header.firmware_version, "25.4.1")
        self.assertEqual(header.compliancy, 13)
        Path(f.name).unlink()

    def test_file_too_small(self):
        f = tempfile.NamedTemporaryFile(suffix=".hoot", delete=False)
        f.write(b"tiny")
        f.close()

        with self.assertRaises(ValueError):
            parse_hoot_header(f.name)
        Path(f.name).unlink()


class TestFindOwlet(unittest.TestCase):
    def test_explicit_path_valid(self):
        # Create a temp executable file
        f = tempfile.NamedTemporaryFile(suffix="_owlet", delete=False)
        f.write(b"#!/bin/sh\n")
        f.close()
        p = Path(f.name)
        p.chmod(0o755)

        result = find_owlet(owlet_path=str(p))
        self.assertEqual(result, p)
        p.unlink()

    def test_explicit_path_not_found(self):
        with self.assertRaises(FileNotFoundError):
            find_owlet(owlet_path="/nonexistent/owlet")

    @patch("shutil.which", return_value=None)
    def test_no_owlet_anywhere(self, mock_which):
        """When no owlet binary exists anywhere, raise FileNotFoundError."""
        with patch("hoot2csv.owlet._OWLET_SEARCH_PATHS", [Path("/nonexistent")]):
            with self.assertRaises(FileNotFoundError):
                find_owlet()

    @patch("shutil.which", return_value="/usr/local/bin/owlet")
    def test_found_on_path(self, mock_which):
        result = find_owlet()
        self.assertEqual(result, Path("/usr/local/bin/owlet"))

    def test_compliancy_matching(self):
        """If owlet binaries exist with compliancy versions, select the right one."""
        # This test checks the actual system - skip if no owlet installed
        try:
            result = find_owlet(compliancy=19)
            self.assertTrue(result.is_file())
            # Should prefer the C19 version
            self.assertIn("C19", result.name)
        except FileNotFoundError:
            self.skipTest("No owlet binary found on this system")


class TestConvertHootToWpilog(unittest.TestCase):
    def test_missing_hoot_file_raises(self):
        from hoot2csv.owlet import convert_hoot_to_wpilog

        with self.assertRaises(FileNotFoundError):
            convert_hoot_to_wpilog("/nonexistent/file.hoot", "/tmp/out.wpilog")


if __name__ == "__main__":
    unittest.main()
