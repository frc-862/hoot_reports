"""Wrapper for CTRE's owlet CLI tool that converts .hoot → .wpilog.

Owlet is a proprietary binary distributed by CTRE. It is bundled with
AdvantageScope and Phoenix Tuner X. This module auto-discovers it and
runs the conversion as a subprocess.
"""

from __future__ import annotations

import os
import struct
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path


@dataclass
class HootHeader:
    device_name: str
    firmware_version: str
    compliancy: int
    start_timestamp: int  # Unix epoch seconds


def parse_hoot_header(path: str | Path) -> HootHeader:
    """Read the 80-byte header from a .hoot file."""
    with open(path, "rb") as f:
        header = f.read(80)
    if len(header) < 80:
        raise ValueError(f"File too small to be a hoot file: {len(header)} bytes")

    device_name = header[0:64].rstrip(b"\x00").decode("ascii", errors="replace")
    firmware_version = header[64:70].rstrip(b"\x00").decode("ascii", errors="replace")
    compliancy = header[70]
    start_timestamp = struct.unpack("<I", header[72:76])[0]

    return HootHeader(
        device_name=device_name,
        firmware_version=firmware_version,
        compliancy=compliancy,
        start_timestamp=start_timestamp,
    )


# Search paths for owlet binaries, in priority order
_OWLET_SEARCH_PATHS = [
    # AdvantageScope bundled owlets (versioned by compliancy)
    Path.home() / "Library" / "Application Support" / "AdvantageScope" / "owlet",
    # Linux AdvantageScope
    Path.home() / ".config" / "AdvantageScope" / "owlet",
    # Phoenix Tuner X (macOS)
    Path("/Applications/Phoenix Tuner X.app/Contents/MacOS"),
]


def find_owlet(compliancy: int | None = None, owlet_path: str | None = None) -> Path:
    """Find an owlet binary, optionally matching a compliancy version.

    Args:
        compliancy: The compliancy version from the hoot file header.
                    If provided, tries to find an owlet with matching -C{n} suffix.
        owlet_path: Explicit path to an owlet binary. If provided, skip search.

    Returns:
        Path to the owlet binary.

    Raises:
        FileNotFoundError: If no suitable owlet binary is found.
    """
    if owlet_path:
        p = Path(owlet_path)
        if p.is_file() and os.access(p, os.X_OK):
            return p
        raise FileNotFoundError(f"Specified owlet not found or not executable: {p}")

    # Check PATH first
    import shutil
    on_path = shutil.which("owlet")
    if on_path:
        return Path(on_path)

    # Search known locations
    candidates: list[tuple[int | None, Path]] = []

    for search_dir in _OWLET_SEARCH_PATHS:
        if not search_dir.is_dir():
            continue
        for entry in search_dir.iterdir():
            name = entry.name
            if not name.startswith("owlet"):
                continue
            if not entry.is_file() or not os.access(entry, os.X_OK):
                continue

            # Parse compliancy from filename like "owlet-26.1.0-C19"
            entry_compliancy = None
            if "-C" in name:
                try:
                    entry_compliancy = int(name.split("-C")[-1])
                except ValueError:
                    pass
            candidates.append((entry_compliancy, entry))

    if not candidates:
        raise FileNotFoundError(
            "Could not find owlet binary. Install AdvantageScope or Phoenix Tuner X, "
            "or pass --owlet-path explicitly."
        )

    # If we have a compliancy requirement, prefer an exact match
    if compliancy is not None:
        for c, p in candidates:
            if c == compliancy:
                return p
        # Fall back to highest compliancy that is >= required
        versioned = [(c, p) for c, p in candidates if c is not None and c >= compliancy]
        if versioned:
            versioned.sort(key=lambda x: x[0])
            return versioned[0][1]

    # No compliancy requirement or no match — return highest version available
    versioned = [(c, p) for c, p in candidates if c is not None]
    if versioned:
        versioned.sort(key=lambda x: x[0], reverse=True)
        return versioned[0][1]

    # Last resort: any owlet
    return candidates[0][1]


def convert_hoot_to_wpilog(
    hoot_path: str | Path,
    wpilog_path: str | Path,
    owlet_path: str | None = None,
    signal_ids: list[str] | None = None,
    unlicensed: bool = True,
) -> Path:
    """Convert a .hoot file to .wpilog using owlet.

    Args:
        hoot_path: Path to the input .hoot file.
        wpilog_path: Path for the output .wpilog file.
        owlet_path: Explicit path to owlet binary. Auto-discovered if None.
        signal_ids: Optional list of signal IDs to export (from owlet --scan).
        unlicensed: Skip Phoenix Pro license checks.

    Returns:
        Path to the output .wpilog file.

    Raises:
        FileNotFoundError: If owlet or hoot file not found.
        RuntimeError: If owlet fails and produces no output.
    """
    hoot_path = Path(hoot_path)
    wpilog_path = Path(wpilog_path)

    if not hoot_path.is_file():
        raise FileNotFoundError(f"Hoot file not found: {hoot_path}")

    header = parse_hoot_header(hoot_path)
    owlet = find_owlet(compliancy=header.compliancy, owlet_path=owlet_path)

    cmd = [str(owlet), str(hoot_path), str(wpilog_path), "-f", "wpilog"]
    if unlicensed:
        cmd.append("--unlicensed")
    if signal_ids:
        cmd.extend(["-s", ",".join(signal_ids)])

    result = subprocess.run(cmd, capture_output=True, text=True)

    # owlet often exits non-zero for truncated logs but still produces valid output
    if not wpilog_path.is_file() or wpilog_path.stat().st_size == 0:
        stderr = result.stderr.strip() if result.stderr else ""
        stdout = result.stdout.strip() if result.stdout else ""
        msg = stderr or stdout or f"owlet exited with code {result.returncode}"
        raise RuntimeError(f"owlet conversion failed: {msg}")

    if result.returncode != 0:
        # Non-fatal: truncated log files commonly cause this
        print(
            f"Warning: owlet exited with code {result.returncode} "
            f"(output file was still produced)",
            file=sys.stderr,
        )

    return wpilog_path


def scan_signals(
    hoot_path: str | Path,
    owlet_path: str | None = None,
) -> list[tuple[str, str]]:
    """Scan a .hoot file for available signals using owlet --scan.

    Returns:
        List of (signal_name, signal_id_hex) tuples.
    """
    hoot_path = Path(hoot_path)
    header = parse_hoot_header(hoot_path)
    owlet = find_owlet(compliancy=header.compliancy, owlet_path=owlet_path)

    # owlet requires an output path even for --scan; use /dev/null
    cmd = [str(owlet), str(hoot_path), os.devnull, "--scan"]
    result = subprocess.run(cmd, capture_output=True, text=True)

    signals = []
    output = result.stdout or result.stderr or ""
    for line in output.strip().splitlines():
        line = line.strip()
        if not line:
            continue
        # Format: "SignalName:                   hexid"
        parts = line.rsplit(None, 1)
        if len(parts) == 2:
            name = parts[0].rstrip(": ")
            sig_id = parts[1]
            signals.append((name, sig_id))
    return signals
