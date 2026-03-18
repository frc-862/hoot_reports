"""Parser for WPILib DataLog (.wpilog) binary format.

Format spec: https://github.com/wpilibsuite/allwpilib/blob/main/wpiutil/doc/datalog.adoc

Header:
  - 6 bytes: "WPILOG" magic
  - 2 bytes: version (uint16 LE, major*256 + minor)
  - 4 bytes: extra header length (uint32 LE)
  - N bytes: extra header data

Records:
  - 1 byte: bit-packed header
      bits 0-1: entry ID field size - 1 (0=1 byte .. 3=4 bytes)
      bits 2-3: payload size field size - 1
      bits 4-6: timestamp field size - 1 (0=1 byte .. 7=8 bytes)
  - variable: entry ID
  - variable: payload size
  - variable: timestamp (microseconds)
  - N bytes: payload

  entry_id == 0 → control record (payload[0] = type: 0=start, 1=finish, 2=set_metadata)
  entry_id >  0 → data record
"""

from __future__ import annotations

import struct
from dataclasses import dataclass, field
from pathlib import Path
from typing import BinaryIO, Iterator


WPILOG_MAGIC = b"WPILOG"

# Control record types
CONTROL_START = 0
CONTROL_FINISH = 1
CONTROL_SET_METADATA = 2


@dataclass
class WpilogHeader:
    version_major: int
    version_minor: int
    extra_header: str


@dataclass
class SignalDef:
    entry_id: int
    name: str
    data_type: str
    metadata: str


@dataclass
class DataRecord:
    entry_id: int
    timestamp_us: int
    payload: bytes


def decode_value(payload: bytes, data_type: str):
    """Decode a data record payload based on its signal type."""
    if data_type == "boolean":
        if len(payload) < 1:
            return None
        return bool(payload[0])
    elif data_type == "double":
        if len(payload) < 8:
            return None
        return struct.unpack("<d", payload[:8])[0]
    elif data_type == "int64":
        if len(payload) < 8:
            return None
        return struct.unpack("<q", payload[:8])[0]
    elif data_type == "float":
        if len(payload) < 4:
            return None
        return struct.unpack("<f", payload[:4])[0]
    elif data_type == "string":
        return payload.decode("utf-8", errors="replace")
    elif data_type == "double[]":
        count = len(payload) // 8
        if count == 0:
            return []
        return list(struct.unpack(f"<{count}d", payload[: count * 8]))
    elif data_type == "int64[]":
        count = len(payload) // 8
        if count == 0:
            return []
        return list(struct.unpack(f"<{count}q", payload[: count * 8]))
    elif data_type == "float[]":
        count = len(payload) // 4
        if count == 0:
            return []
        return list(struct.unpack(f"<{count}f", payload[: count * 4]))
    elif data_type == "boolean[]":
        return [bool(b) for b in payload]
    elif data_type == "string[]":
        # WPILib string arrays: each string is length-prefixed (uint32 LE)
        result = []
        offset = 0
        while offset + 4 <= len(payload):
            slen = struct.unpack("<I", payload[offset : offset + 4])[0]
            offset += 4
            if offset + slen > len(payload):
                break
            result.append(payload[offset : offset + slen].decode("utf-8", errors="replace"))
            offset += slen
        return result
    else:
        # raw / struct types — return hex
        return payload.hex()


def _read_exact(f: BinaryIO, n: int) -> bytes:
    """Read exactly n bytes or raise EOFError."""
    data = f.read(n)
    if len(data) < n:
        raise EOFError(f"Expected {n} bytes, got {len(data)}")
    return data


def _parse_control_start(payload: bytes) -> SignalDef | None:
    """Parse a control start record payload into a SignalDef."""
    if len(payload) < 9:
        return None
    entry_id = struct.unpack("<I", payload[1:5])[0]
    name_len = struct.unpack("<I", payload[5:9])[0]
    offset = 9
    if offset + name_len > len(payload):
        return None
    name = payload[offset : offset + name_len].decode("utf-8", errors="replace")
    offset += name_len

    if offset + 4 > len(payload):
        return SignalDef(entry_id, name, "", "")
    type_len = struct.unpack("<I", payload[offset : offset + 4])[0]
    offset += 4
    if offset + type_len > len(payload):
        return SignalDef(entry_id, name, "", "")
    data_type = payload[offset : offset + type_len].decode("utf-8", errors="replace")
    offset += type_len

    metadata = ""
    if offset + 4 <= len(payload):
        meta_len = struct.unpack("<I", payload[offset : offset + 4])[0]
        offset += 4
        if offset + meta_len <= len(payload):
            metadata = payload[offset : offset + meta_len].decode("utf-8", errors="replace")

    return SignalDef(entry_id, name, data_type, metadata)


class WpilogReader:
    """Streaming reader for WPILOG files."""

    def __init__(self, path: str | Path):
        self.path = Path(path)
        self._signals: dict[int, SignalDef] = {}
        self._header: WpilogHeader | None = None

    @property
    def header(self) -> WpilogHeader:
        if self._header is None:
            self._read_header()
        return self._header

    @property
    def signals(self) -> dict[int, SignalDef]:
        """Signal definitions discovered so far. Populated during iteration."""
        return self._signals

    def _read_header(self) -> int:
        """Read and validate the file header. Returns offset where records begin."""
        with open(self.path, "rb") as f:
            magic = f.read(6)
            if magic != WPILOG_MAGIC:
                raise ValueError(f"Not a WPILOG file: bad magic {magic!r}")
            version = struct.unpack("<H", _read_exact(f, 2))[0]
            extra_len = struct.unpack("<I", _read_exact(f, 4))[0]
            extra = f.read(extra_len).decode("utf-8", errors="replace")
            self._header = WpilogHeader(
                version_major=version >> 8,
                version_minor=version & 0xFF,
                extra_header=extra,
            )
            return f.tell()

    def scan_signals(self) -> dict[int, SignalDef]:
        """Read the entire file to collect all signal definitions."""
        for _ in self.records():
            pass
        return self._signals

    def records(self) -> Iterator[DataRecord]:
        """Iterate over all data records, also populating self.signals."""
        with open(self.path, "rb") as f:
            # Skip header
            f.read(6)  # magic
            f.read(2)  # version
            extra_len = struct.unpack("<I", f.read(4))[0]
            f.read(extra_len)

            # Also parse header if not done yet
            if self._header is None:
                f.seek(0)
                self._read_header()
                # re-seek past header
                f.seek(12 + extra_len)

            while True:
                hdr_bytes = f.read(1)
                if not hdr_bytes:
                    break
                hdr = hdr_bytes[0]

                entry_id_len = (hdr & 0x03) + 1
                payload_size_len = ((hdr >> 2) & 0x03) + 1
                timestamp_len = ((hdr >> 4) & 0x07) + 1

                raw = f.read(entry_id_len + payload_size_len + timestamp_len)
                if len(raw) < entry_id_len + payload_size_len + timestamp_len:
                    break

                entry_id = int.from_bytes(raw[:entry_id_len], "little")
                payload_size = int.from_bytes(
                    raw[entry_id_len : entry_id_len + payload_size_len], "little"
                )
                timestamp = int.from_bytes(
                    raw[entry_id_len + payload_size_len :], "little"
                )

                payload = f.read(payload_size)
                if len(payload) < payload_size:
                    break

                if entry_id == 0:
                    # Control record
                    if payload and payload[0] == CONTROL_START:
                        sig = _parse_control_start(payload)
                        if sig:
                            self._signals[sig.entry_id] = sig
                    # We don't yield control records
                    continue

                yield DataRecord(entry_id, timestamp, payload)
