#!/usr/bin/env python3
"""Trim all CSV files in the current directory to only include data from the match timeline.

Uses find_mode_sequence to detect the Autonomous -> Teleop -> Disabled match window
from custom_signals.csv, then filters every CSV to that time range.
"""

import csv
import glob
import os
import sys

from find_mode_sequence import find_match_sequences, print_sequences

SIGNALS_FILE = "custom_signals.csv"


def trim_csv(filepath, t_start, t_end):
    """Trim a CSV file to only include rows where timestamp is in [t_start, t_end].

    Overwrites the file in place. Returns (original_rows, kept_rows).
    """
    rows = []
    with open(filepath, newline="") as f:
        reader = csv.reader(f)
        header = next(reader)
        for row in reader:
            try:
                ts = float(row[0])
            except (ValueError, IndexError):
                continue
            if t_start <= ts <= t_end:
                rows.append(row)

    original_count = sum(1 for _ in open(filepath)) - 1  # minus header
    with open(filepath, "w", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(header)
        writer.writerows(rows)

    return original_count, len(rows)


def main():
    directory = sys.argv[1] if len(sys.argv) > 1 else "."
    signals_path = os.path.join(directory, SIGNALS_FILE)

    sequences = find_match_sequences(signals_path)
    if not sequences:
        print("No match sequences found. Aborting.")
        sys.exit(1)

    print_sequences(sequences)

    if len(sequences) > 1:
        print("Multiple matches found. Using the first one.")

    match = sequences[0]
    t_start = match["auto_start"]
    t_end = match["match_end"]

    print(f"Trimming all CSVs to [{t_start:.3f}s, {t_end:.3f}s]\n")

    csv_files = sorted(glob.glob(os.path.join(directory, "*.csv")))
    for filepath in csv_files:
        original, kept = trim_csv(filepath, t_start, t_end)
        name = os.path.basename(filepath)
        print(f"  {name}: {original} -> {kept} rows")

    print("\nDone.")


if __name__ == "__main__":
    main()
