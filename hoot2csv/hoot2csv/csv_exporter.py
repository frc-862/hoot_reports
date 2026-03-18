"""Export parsed WPILOG data to CSV files."""

from __future__ import annotations

import csv
import math
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator

from .wpilog_parser import DataRecord, SignalDef, WpilogReader, decode_value


@dataclass
class ExportOptions:
    output_dir: Path
    mode: str = "per_device"  # "per_device", "per_signal", "single"
    devices: list[str] | None = None  # filter to these devices
    signal_names: list[str] | None = None  # filter to these signal names
    timestamp_format: str = "seconds"  # "seconds" (from session start) or "microseconds"


def _parse_signal_name(full_name: str) -> tuple[str, str]:
    """Split 'Phoenix6/TalonFX-1/Position' → ('TalonFX-1', 'Position').

    For top-level signals like 'RobotEnable', returns ('_custom', 'RobotEnable').
    For 'DS:IsDSAttached', returns ('_custom', 'DS:IsDSAttached').
    """
    parts = full_name.split("/")
    if len(parts) >= 3 and parts[0] == "Phoenix6":
        device = parts[1]
        signal = "/".join(parts[2:])
        return device, signal
    elif len(parts) >= 2 and parts[0] != "Phoenix6":
        # e.g. "DriveState/Pose" → ("_custom", "DriveState/Pose")
        return "_custom", full_name
    else:
        return "_custom", full_name


def _expand_array_columns(signal_name: str, values: list) -> dict[str, float]:
    """Expand a double[] value into individual named columns.

    Known array layouts:
      Pose → [x, y, theta]
      ModuleStates/ModuleTargets → [speed0, angle0, speed1, angle1, ...]
    """
    result = {}
    if not values:
        return result

    lower = signal_name.lower()
    if "pose" in lower and len(values) == 3:
        for suffix, v in zip(["_x", "_y", "_theta"], values):
            result[signal_name + suffix] = v
    elif ("modulestates" in lower or "moduletargets" in lower) and len(values) % 2 == 0:
        for i in range(0, len(values), 2):
            idx = i // 2
            result[f"{signal_name}_speed{idx}"] = values[i]
            result[f"{signal_name}_angle{idx}"] = values[i + 1]
    else:
        for i, v in enumerate(values):
            result[f"{signal_name}_{i}"] = v
    return result


def _should_include(
    device: str,
    signal_name: str,
    options: ExportOptions,
) -> bool:
    """Check if a signal passes the user's filter."""
    if options.devices and device not in options.devices:
        return False
    if options.signal_names:
        # Match against the short signal name
        base = signal_name.split("/")[-1]
        if not any(f.lower() in base.lower() for f in options.signal_names):
            return False
    return True


def export(reader: WpilogReader, options: ExportOptions) -> list[Path]:
    """Export WPILOG data to CSV files.

    Returns list of created CSV file paths.
    """
    options.output_dir.mkdir(parents=True, exist_ok=True)

    # First pass: collect all data grouped by device
    # device → signal_short_name → [(timestamp_us, decoded_value)]
    device_data: dict[str, dict[str, list[tuple[int, object]]]] = defaultdict(
        lambda: defaultdict(list)
    )
    # Track array signal column names for expansion
    array_columns: dict[str, dict[str, list[str]]] = defaultdict(
        lambda: defaultdict(list)
    )

    min_timestamp = math.inf

    for record in reader.records():
        sig = reader.signals.get(record.entry_id)
        if sig is None:
            continue

        device, signal_name = _parse_signal_name(sig.name)
        if not _should_include(device, signal_name, options):
            continue

        value = decode_value(record.payload, sig.data_type)
        if value is None:
            continue

        ts = record.timestamp_us
        if ts < min_timestamp:
            min_timestamp = ts

        if isinstance(value, list):
            expanded = _expand_array_columns(signal_name, value)
            for col_name, col_val in expanded.items():
                device_data[device][col_name].append((ts, col_val))
                if col_name not in array_columns[device].get(signal_name, []):
                    array_columns[device].setdefault(signal_name, []).append(col_name)
        else:
            device_data[device][signal_name].append((ts, value))

    if min_timestamp == math.inf:
        min_timestamp = 0

    if options.mode == "per_device":
        return _export_per_device(device_data, min_timestamp, options)
    elif options.mode == "per_signal":
        return _export_per_signal(device_data, min_timestamp, options)
    elif options.mode == "single":
        return _export_single(device_data, min_timestamp, options)
    else:
        raise ValueError(f"Unknown export mode: {options.mode}")


def _format_timestamp(ts_us: int, min_ts: int, fmt: str) -> str:
    if fmt == "seconds":
        return f"{(ts_us - min_ts) / 1_000_000:.6f}"
    else:
        return str(ts_us)


def _export_per_device(
    device_data: dict[str, dict[str, list[tuple[int, object]]]],
    min_ts: int,
    options: ExportOptions,
) -> list[Path]:
    created = []
    for device, signals in sorted(device_data.items()):
        filename = ("custom_signals" if device == "_custom" else device) + ".csv"
        filepath = options.output_dir / filename

        # Collect all unique timestamps across all signals for this device
        all_timestamps: set[int] = set()
        for ts_list in signals.values():
            for ts, _ in ts_list:
                all_timestamps.add(ts)

        sorted_ts = sorted(all_timestamps)
        if not sorted_ts:
            continue

        # Build column order: sort signal names
        col_names = sorted(signals.keys())

        # Build a lookup: signal_name → {timestamp → value}
        sig_latest: dict[str, dict[int, object]] = {}
        for sig_name, ts_list in signals.items():
            sig_latest[sig_name] = {ts: val for ts, val in ts_list}

        with open(filepath, "w", newline="") as f:
            writer = csv.writer(f)
            writer.writerow(["timestamp"] + col_names)

            # Forward-fill: track last known value per signal
            last_val: dict[str, object] = {c: "" for c in col_names}
            for ts in sorted_ts:
                row = [_format_timestamp(ts, min_ts, options.timestamp_format)]
                for col in col_names:
                    if ts in sig_latest[col]:
                        last_val[col] = sig_latest[col][ts]
                    row.append(last_val[col])
                writer.writerow(row)

        created.append(filepath)
    return created


def _export_per_signal(
    device_data: dict[str, dict[str, list[tuple[int, object]]]],
    min_ts: int,
    options: ExportOptions,
) -> list[Path]:
    created = []
    for device, signals in sorted(device_data.items()):
        device_prefix = "custom" if device == "_custom" else device
        for sig_name, ts_list in sorted(signals.items()):
            # Sanitize filename
            safe_name = sig_name.replace("/", "_").replace(":", "_")
            filename = f"{device_prefix}_{safe_name}.csv"
            filepath = options.output_dir / filename

            with open(filepath, "w", newline="") as f:
                writer = csv.writer(f)
                writer.writerow(["timestamp", sig_name])
                for ts, val in sorted(ts_list):
                    writer.writerow([_format_timestamp(ts, min_ts, options.timestamp_format), val])

            created.append(filepath)
    return created


def _export_single(
    device_data: dict[str, dict[str, list[tuple[int, object]]]],
    min_ts: int,
    options: ExportOptions,
) -> list[Path]:
    filepath = options.output_dir / "all_signals.csv"

    # Flatten: build fully-qualified column names
    all_columns: list[str] = []
    col_data: dict[str, dict[int, object]] = {}
    all_timestamps: set[int] = set()

    for device, signals in sorted(device_data.items()):
        prefix = "" if device == "_custom" else device + "/"
        for sig_name, ts_list in sorted(signals.items()):
            full_name = prefix + sig_name
            all_columns.append(full_name)
            col_data[full_name] = {ts: val for ts, val in ts_list}
            for ts, _ in ts_list:
                all_timestamps.add(ts)

    sorted_ts = sorted(all_timestamps)
    if not sorted_ts:
        return []

    with open(filepath, "w", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["timestamp"] + all_columns)

        last_val: dict[str, object] = {c: "" for c in all_columns}
        for ts in sorted_ts:
            row = [_format_timestamp(ts, min_ts, options.timestamp_format)]
            for col in all_columns:
                if ts in col_data[col]:
                    last_val[col] = col_data[col][ts]
                row.append(last_val[col])
            writer.writerow(row)

    return [filepath]
