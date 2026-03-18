#!/usr/bin/env python3
"""Find time ranges where RobotMode transitions: Autonomous -> Teleop -> Disabled.

In FRC matches, the sequence is actually:
  Autonomous -> (brief Disabled gap) -> Teleop -> Disabled
This program detects that full match pattern.
"""

import csv
import sys


def find_match_sequences(filename="custom_signals.csv"):
    # Read only the timestamp and RobotMode columns, tracking mode transitions
    transitions = []  # list of (timestamp, mode) at each change
    last_mode = None

    with open(filename, newline="") as f:
        reader = csv.DictReader(f)
        for row in reader:
            mode = row["RobotMode"].strip() if row["RobotMode"].strip() else None
            if mode and mode != last_mode:
                transitions.append((float(row["timestamp"]), mode))
                last_mode = mode

    # Find FRC match sequences: Autonomous -> Disabled -> Teleop -> Disabled
    # The brief Disabled between Auto and Teleop is the normal match transition.
    # After Teleop starts there may be many rapid Teleop/Disabled flickers,
    # so we find the *last* Disabled that follows before the next Autonomous
    # (or end of data) to capture the full teleop period.
    sequences = []
    i = 0
    while i < len(transitions) - 3:
        t_auto, m_auto = transitions[i]
        t_gap, m_gap = transitions[i + 1]
        t_teleop, m_teleop = transitions[i + 2]

        if m_auto == "Autonomous" and m_gap == "Disabled" and m_teleop == "Teleop":
            # Found the start of a match. Now find the final Disabled —
            # scan forward until we hit another Autonomous or run out of data.
            # The last Disabled timestamp before that boundary is the match end.
            last_disabled_ts = None
            j = i + 3
            while j < len(transitions):
                t_j, m_j = transitions[j]
                if m_j == "Autonomous":
                    break
                if m_j == "Disabled":
                    last_disabled_ts = t_j
                j += 1

            if last_disabled_ts is None:
                # No Disabled found after Teleop (shouldn't happen, but handle it)
                i += 1
                continue

            sequences.append({
                "auto_start": t_auto,
                "auto_end": t_gap,
                "teleop_start": t_teleop,
                "match_end": last_disabled_ts,
                "auto_duration": t_gap - t_auto,
                "teleop_duration": last_disabled_ts - t_teleop,
                "total_duration": last_disabled_ts - t_auto,
            })
            i = j  # skip past this match
        else:
            i += 1

    return sequences


def print_sequences(sequences):
    if not sequences:
        print("No Autonomous -> Teleop -> Disabled match sequences found.")
        return

    print(f"Found {len(sequences)} FRC match sequence(s)\n")
    for idx, seq in enumerate(sequences, 1):
        print(f"--- Match {idx} ---")
        print(f"  Autonomous:  {seq['auto_start']:.3f}s  -  {seq['auto_end']:.3f}s  ({seq['auto_duration']:.3f}s)")
        print(f"  Teleop:      {seq['teleop_start']:.3f}s  -  {seq['match_end']:.3f}s  ({seq['teleop_duration']:.3f}s)")
        print(f"  Total match: {seq['auto_start']:.3f}s  -  {seq['match_end']:.3f}s  ({seq['total_duration']:.3f}s)")
        print()


if __name__ == "__main__":
    filename = sys.argv[1] if len(sys.argv) > 1 else "custom_signals.csv"
    print_sequences(find_match_sequences(filename))
