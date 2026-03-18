# hoot2csv

Extract CTRE `.hoot` robot log files into CSV for analysis.

`.hoot` is the proprietary binary log format produced by CTRE's Phoenix 6 framework on FRC robots. It captures CAN bus telemetry from devices like TalonFX motors, CANcoders, and Pigeon2 IMUs. This tool converts those logs into CSV files you can open in Excel, Google Sheets, or load into Python/MATLAB for analysis.

## Requirements

- **Python 3.10+** (no pip dependencies — stdlib only)
- **owlet** — CTRE's converter binary, which comes bundled with either:
  - [AdvantageScope](https://github.com/Mechanical-Advantage/AdvantageScope) (recommended)
  - [Phoenix Tuner X](https://pro.docs.ctr-electronics.com/en/latest/docs/tuner/index.html)

  The tool auto-discovers owlet from these installations. You can also pass `--owlet-path` explicitly.

## Quick Start

```bash
# Default: one CSV per device
python3 -m hoot2csv "Philly Lightning Robotics March 8 2026.hoot"

# Output goes to <filename>_csv/ in the same directory
```

## Usage

```
python3 -m hoot2csv <input.hoot> [options]

Options:
  -o, --output-dir DIR       Output directory (default: <input>_csv/)
  --mode MODE                Export mode: per_device, per_signal, single
  --devices LIST             Comma-separated device filter (e.g. TalonFX-1,Pigeon2-23)
  --signals LIST             Comma-separated signal filter (e.g. Position,Velocity)
  --timestamp FORMAT         seconds (default) or microseconds
  --owlet-path PATH          Explicit path to owlet binary
  --keep-wpilog              Keep the intermediate .wpilog file
  --scan                     List available signals and exit
```

### Export Modes

**`per_device`** (default) — One CSV per device. All signals for that device as columns, with forward-filled values when signals update at different rates.

```
output/
├── TalonFX-1.csv
├── TalonFX-2.csv
├── Pigeon2-23.csv
├── CANcoder-31.csv
└── custom_signals.csv    # RobotEnable, RobotMode, DriveState, etc.
```

**`per_signal`** — One CSV per signal, with just timestamp and value columns. Good for importing individual signals.

**`single`** — Everything in one `all_signals.csv`. Wide format with one column per signal across all devices. Can be very large.

### Examples

```bash
# Only TalonFX-1 position and velocity
python3 -m hoot2csv input.hoot --devices TalonFX-1 --signals Position,Velocity

# All devices, all signals, one big CSV
python3 -m hoot2csv input.hoot --mode single -o ./analysis

# List what's in the file
python3 -m hoot2csv input.hoot --scan

# Keep the intermediate .wpilog for use with other tools
python3 -m hoot2csv input.hoot --keep-wpilog
```

## How It Works

```
.hoot file → [owlet CLI] → .wpilog (temp) → [Python parser] → .csv files
```

1. **owlet** (CTRE's proprietary tool) decodes the `.hoot` binary into WPILib DataLog (`.wpilog`) format
2. The WPILOG parser reads the documented binary format, extracting signal definitions and timestamped data records
3. The CSV exporter groups signals by device, decodes values by type, and writes the output

The tool handles truncated log files gracefully — owlet reports an error at the end of logs that were cut short (e.g., robot powered off mid-match), but the successfully decoded data is still exported.

## Signals

A typical `.hoot` file from a CTRE CANivore contains signals like:

| Device | Signals |
|---|---|
| TalonFX motors | Position, Velocity, SupplyVoltage, StatorCurrent, SupplyCurrent, MotorVoltage, DeviceTemp, and more |
| CANcoders | Position, AbsolutePosition, Velocity, MagnetHealth, SupplyVoltage |
| Pigeon2 IMU | Yaw, Pitch, Roll, AngularVelocity (X/Y/Z), Acceleration (X/Y/Z), Gravity vectors, Quaternion |
| Custom | RobotEnable, RobotMode, DriveState/Pose, DriveState/ModuleStates |

Array signals like `DriveState/Pose` are automatically expanded into separate columns (`Pose_x`, `Pose_y`, `Pose_theta`). Module state arrays expand into `speed0`, `angle0`, `speed1`, `angle1`, etc.

## Tests

```bash
# Unit tests (no owlet or .hoot file needed)
python3 -m unittest discover -s hoot2csv/tests -p "test_wpilog_parser.py" -v
python3 -m unittest discover -s hoot2csv/tests -p "test_csv_exporter.py" -v
python3 -m unittest discover -s hoot2csv/tests -p "test_owlet.py" -v

# Integration tests (requires owlet + a .hoot file at ~/Downloads/)
python3 -m unittest hoot2csv.tests.test_integration -v

# All tests
python3 -m unittest discover -s hoot2csv/tests -v
```

## Project Structure

```
hoot2csv/
├── __init__.py
├── __main__.py            # CLI entry point
├── owlet.py               # owlet subprocess wrapper + hoot header parser
├── wpilog_parser.py       # WPILOG binary format parser
├── csv_exporter.py        # Signal data → CSV output
└── tests/
    ├── test_wpilog_parser.py   # 28 tests — header, records, all data types, edge cases
    ├── test_csv_exporter.py    # 21 tests — all export modes, filtering, array expansion
    ├── test_owlet.py           # 10 tests — header parsing, owlet discovery, error handling
    └── test_integration.py     #  6 tests — end-to-end with real .hoot file
```
