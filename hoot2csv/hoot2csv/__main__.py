"""CLI entry point for hoot2csv.

Usage:
    python -m hoot2csv input.hoot [options]
"""

from __future__ import annotations

import argparse
import sys
import tempfile
from pathlib import Path

from .csv_exporter import ExportOptions, export
from .owlet import convert_hoot_to_wpilog, parse_hoot_header, scan_signals
from .wpilog_parser import WpilogReader


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="hoot2csv",
        description="Extract CTRE .hoot robot logs to CSV files.",
    )
    parser.add_argument("input", help="Path to .hoot file")
    parser.add_argument(
        "-o", "--output-dir",
        default=None,
        help="Output directory for CSV files (default: same directory as input file)",
    )
    parser.add_argument(
        "--mode",
        choices=["per_device", "per_signal", "single"],
        default="per_device",
        help="Export mode (default: per_device)",
    )
    parser.add_argument(
        "--devices",
        default=None,
        help="Comma-separated list of device names to include (e.g. 'TalonFX-1,Pigeon2-23')",
    )
    parser.add_argument(
        "--signals",
        default=None,
        help="Comma-separated list of signal names to include (e.g. 'Position,Velocity')",
    )
    parser.add_argument(
        "--owlet-path",
        default=None,
        help="Explicit path to owlet binary",
    )
    parser.add_argument(
        "--timestamp",
        choices=["seconds", "microseconds"],
        default="seconds",
        help="Timestamp format (default: seconds from session start)",
    )
    parser.add_argument(
        "--scan",
        action="store_true",
        help="List available signals in the .hoot file and exit",
    )
    parser.add_argument(
        "--keep-wpilog",
        action="store_true",
        help="Keep the intermediate .wpilog file instead of deleting it",
    )

    args = parser.parse_args(argv)
    hoot_path = Path(args.input)

    if not hoot_path.is_file():
        print(f"Error: file not found: {hoot_path}", file=sys.stderr)
        return 1

    # Print header info
    header = parse_hoot_header(hoot_path)
    print(f"Device: {header.device_name}")
    print(f"Firmware: {header.firmware_version}")
    print(f"Compliancy: {header.compliancy}")

    import datetime
    start_dt = datetime.datetime.fromtimestamp(header.start_timestamp, tz=datetime.timezone.utc)
    print(f"Start time: {start_dt.isoformat()}")

    if args.scan:
        print("\nScanning signals...")
        signals = scan_signals(hoot_path, owlet_path=args.owlet_path)
        for name, sig_id in signals:
            print(f"  {name:<60s} {sig_id}")
        print(f"\n{len(signals)} signals found.")
        return 0

    # Determine output directory
    if args.output_dir:
        output_dir = Path(args.output_dir)
    else:
        output_dir = hoot_path.parent / (hoot_path.stem + "_csv")

    # Convert hoot → wpilog
    print("\nConverting .hoot to .wpilog...")
    if args.keep_wpilog:
        wpilog_path = output_dir / (hoot_path.stem + ".wpilog")
        output_dir.mkdir(parents=True, exist_ok=True)
        convert_hoot_to_wpilog(hoot_path, wpilog_path, owlet_path=args.owlet_path)
        tmp_cleanup = None
    else:
        tmp_dir = tempfile.mkdtemp(prefix="hoot2csv_")
        wpilog_path = Path(tmp_dir) / "converted.wpilog"
        convert_hoot_to_wpilog(hoot_path, wpilog_path, owlet_path=args.owlet_path)
        tmp_cleanup = tmp_dir

    try:
        # Parse and export
        print("Parsing WPILOG and exporting to CSV...")
        reader = WpilogReader(wpilog_path)

        options = ExportOptions(
            output_dir=output_dir,
            mode=args.mode,
            devices=args.devices.split(",") if args.devices else None,
            signal_names=args.signals.split(",") if args.signals else None,
            timestamp_format=args.timestamp,
        )

        created = export(reader, options)

        print(f"\nExported {len(reader.signals)} signals to {len(created)} CSV file(s):")
        for p in created:
            size_kb = p.stat().st_size / 1024
            print(f"  {p.name} ({size_kb:.0f} KB)")
        print(f"\nOutput directory: {output_dir}")

    finally:
        if tmp_cleanup:
            import shutil
            shutil.rmtree(tmp_cleanup, ignore_errors=True)

    return 0


if __name__ == "__main__":
    sys.exit(main())
