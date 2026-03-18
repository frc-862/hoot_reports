#!/usr/bin/env python3
"""Analyze shooter flywheel data to detect shots, fire rate, and recovery time.

Reads TalonFX-15 (Shooter Left) and TalonFX-16 (Shooter Right) CSV data.
Detects shots by finding velocity dips while the flywheel is at shooting speed.

Usage:
    python3 shooter_analysis.py [--title "Match Title"] [--data data/] [--names motor_names.yaml] [--output plots/]
"""

import argparse
import csv
import logging
import os
import sys
import warnings
from io import BytesIO

from fpdf import FPDF
import matplotlib.pyplot as plt
import matplotlib.patches as mpatches
import numpy as np
import yaml

from find_mode_sequence import find_match_sequences

# -- Detection parameters --
SHOOT_VELOCITY_THRESHOLD = 40.0   # rps — flywheel is "at shooting speed" above this
DIP_DEPTH_THRESHOLD = 5.0         # rps — minimum velocity drop to count as a shot
MAX_DIP_DEPTH = 35.0              # rps — dips larger than this are spin-downs, not shots
MAX_RECOVERY_TIME = 0.5           # seconds — real shots recover quickly; longer = spin-down
MIN_SHOT_INTERVAL = 0.08          # seconds — debounce: ignore dips closer than this
RECOVERY_FRACTION = 0.95          # recovered when velocity reaches 95% of pre-shot speed
LOW_VOLTAGE_THRESHOLD = 7.0       # volts


def load_motor_names(yaml_path="motor_names.yaml"):
    with open(yaml_path) as f:
        return yaml.safe_load(f)


def load_talon_data(filepath):
    """Load timestamp, Velocity, SupplyVoltage, SupplyCurrent, StatorCurrent."""
    timestamps = []
    velocity = []
    supply_voltage = []
    supply_current = []
    stator_current = []

    with open(filepath, newline="") as f:
        reader = csv.DictReader(f)
        for row in reader:
            try:
                ts = float(row["timestamp"])
                v = float(row["Velocity"]) if row["Velocity"] else None
                sv = float(row["SupplyVoltage"]) if row["SupplyVoltage"] else None
                sc = float(row["SupplyCurrent"]) if row["SupplyCurrent"] else None
                st = float(row["StatorCurrent"]) if row["StatorCurrent"] else None
            except (ValueError, KeyError):
                continue
            if v is not None:
                timestamps.append(ts)
                velocity.append(v)
                supply_voltage.append(sv if sv is not None else 0.0)
                supply_current.append(sc if sc is not None else 0.0)
                stator_current.append(st if st is not None else 0.0)

    return {
        "timestamp": np.array(timestamps),
        "velocity": np.array(velocity),
        "supply_voltage": np.array(supply_voltage),
        "supply_current": np.array(supply_current),
        "stator_current": np.array(stator_current),
    }


def smooth(arr, window=15):
    """Simple moving average smoother."""
    if len(arr) < window:
        return arr
    kernel = np.ones(window) / window
    # Pad edges to avoid shrinking
    padded = np.pad(arr, (window // 2, window // 2), mode="edge")
    return np.convolve(padded, kernel, mode="valid")[:len(arr)]


def detect_shots(ts, velocity):
    """Detect shot events from flywheel velocity data.

    A shot is a significant velocity dip while the flywheel is at shooting speed.
    Returns a list of shot dicts with timing and velocity info.
    """
    vel_smooth = smooth(velocity)

    shots = []
    i = 0
    n = len(ts)

    while i < n:
        # Skip until flywheel is at shooting speed
        if vel_smooth[i] < SHOOT_VELOCITY_THRESHOLD:
            i += 1
            continue

        # We're at shooting speed. Track the pre-shot velocity.
        pre_shot_vel = vel_smooth[i]

        # Look for a dip: velocity dropping significantly
        j = i + 1
        while j < n and vel_smooth[j] >= SHOOT_VELOCITY_THRESHOLD - DIP_DEPTH_THRESHOLD:
            # Update pre-shot velocity as the recent high
            if vel_smooth[j] > pre_shot_vel:
                pre_shot_vel = vel_smooth[j]

            # Check for a dip from the recent peak
            if pre_shot_vel - vel_smooth[j] >= DIP_DEPTH_THRESHOLD:
                # Found start of a dip. Find the minimum.
                dip_start_idx = j
                dip_min_vel = vel_smooth[j]
                dip_min_idx = j
                k = j + 1

                # Scan through the dip to find the minimum
                while k < n and vel_smooth[k] < pre_shot_vel - DIP_DEPTH_THRESHOLD * 0.5:
                    if vel_smooth[k] < dip_min_vel:
                        dip_min_vel = vel_smooth[k]
                        dip_min_idx = k
                    k += 1

                # Find recovery point: when velocity gets back to RECOVERY_FRACTION of pre-shot
                recovery_target = pre_shot_vel * RECOVERY_FRACTION
                recovery_idx = k
                while recovery_idx < n and vel_smooth[recovery_idx] < recovery_target:
                    recovery_idx += 1
                if recovery_idx >= n:
                    recovery_idx = n - 1

                shot = {
                    "time": ts[dip_min_idx],
                    "pre_shot_vel": pre_shot_vel,
                    "dip_vel": dip_min_vel,
                    "dip_depth": pre_shot_vel - dip_min_vel,
                    "dip_start_time": ts[dip_start_idx],
                    "dip_min_time": ts[dip_min_idx],
                    "recovery_time": ts[recovery_idx] - ts[dip_min_idx],
                    "recovery_vel": vel_smooth[recovery_idx],
                }

                # Filter: skip flywheel spin-downs (too deep or too slow to recover)
                if shot["dip_depth"] > MAX_DIP_DEPTH or shot["recovery_time"] > MAX_RECOVERY_TIME:
                    j = k
                    pre_shot_vel = vel_smooth[min(recovery_idx, n - 1)]
                    continue

                # Debounce: skip if too close to last shot
                if shots and shot["time"] - shots[-1]["time"] < MIN_SHOT_INTERVAL:
                    j = k
                    continue

                shots.append(shot)

                # Resume scanning from after the recovery
                j = recovery_idx
                pre_shot_vel = vel_smooth[min(recovery_idx, n - 1)]
                continue

            j += 1

        i = max(j, i + 1)

    return shots


def classify_shots(shots, match):
    """Split shots into autonomous and teleop phases."""
    auto_shots = [s for s in shots if s["time"] <= match["auto_end"]]
    teleop_shots = [s for s in shots if s["time"] >= match["teleop_start"]]
    return auto_shots, teleop_shots


def print_shot_report(shots, auto_shots, teleop_shots, match):
    """Print a text summary of the shot analysis."""
    t_start = match["auto_start"]

    print(f"\n{'='*60}")
    print(f"  SHOOTER ANALYSIS — {len(shots)} total shots detected")
    print(f"{'='*60}\n")

    if not shots:
        print("  No shots detected.")
        return

    # Overall stats
    dip_depths = [s["dip_depth"] for s in shots]
    recovery_times = [s["recovery_time"] for s in shots]
    intervals = [shots[i+1]["time"] - shots[i]["time"] for i in range(len(shots)-1)]

    print(f"  Overall:")
    print(f"    Shots:          {len(shots)}")
    print(f"    Avg dip depth:  {np.mean(dip_depths):.1f} rps")
    print(f"    Avg recovery:   {np.mean(recovery_times)*1000:.0f} ms")
    if intervals:
        print(f"    Avg interval:   {np.mean(intervals)*1000:.0f} ms")
    print()

    for label, phase_shots in [("Autonomous", auto_shots), ("Teleop", teleop_shots)]:
        print(f"  {label}: {len(phase_shots)} shots")
        if not phase_shots:
            continue
        pd = [s["dip_depth"] for s in phase_shots]
        pr = [s["recovery_time"] for s in phase_shots]
        pi = [phase_shots[i+1]["time"] - phase_shots[i]["time"] for i in range(len(phase_shots)-1)]
        print(f"    Avg dip depth:  {np.mean(pd):.1f} rps")
        print(f"    Avg recovery:   {np.mean(pr)*1000:.0f} ms")
        if pi:
            print(f"    Avg interval:   {np.mean(pi)*1000:.0f} ms")
            print(f"    Fire rate:      {1/np.mean(pi):.1f} shots/s")
        print(f"    Shot times (match-relative):")
        for s in phase_shots:
            mt = s["time"] - t_start
            print(f"      {mt:6.2f}s  vel {s['pre_shot_vel']:.0f}->{s['dip_vel']:.0f} rps"
                  f"  (dip {s['dip_depth']:.1f}, recovery {s['recovery_time']*1000:.0f}ms)")
        print()


def shade_low_voltage(ax, t, voltage, threshold=LOW_VOLTAGE_THRESHOLD):
    """Shade time regions where voltage drops below threshold."""
    below = voltage < threshold
    if not np.any(below):
        return
    changes = np.diff(below.astype(int))
    starts = np.where(changes == 1)[0] + 1
    ends = np.where(changes == -1)[0] + 1
    if below[0]:
        starts = np.concatenate(([0], starts))
    if below[-1]:
        ends = np.concatenate((ends, [len(below)]))
    for s, e in zip(starts, ends):
        ax.axvspan(t[s], t[min(e, len(t) - 1)], alpha=0.20, color="red", zorder=0)


def shade_match_phases(ax, match, t_start):
    """Add auto/teleop shading to an axes."""
    ax.axvspan(0, match["auto_end"] - t_start, alpha=0.08, color="green")
    ax.axvspan(match["teleop_start"] - t_start, match["match_end"] - t_start, alpha=0.08, color="blue")


def make_velocity_overview(left_data, right_data, shots, match):
    """Full-match velocity plot with shot markers for both motors."""
    t_start = match["auto_start"]

    fig, (ax_l, ax_r) = plt.subplots(2, 1, figsize=(16, 8), sharex=True)

    for ax, data, label in [(ax_l, left_data, "Shooter Left"), (ax_r, right_data, "Shooter Right")]:
        t = data["timestamp"] - t_start
        shade_match_phases(ax, match, t_start)
        shade_low_voltage(ax, t, data["supply_voltage"])
        ax.plot(t, data["velocity"], linewidth=0.4, alpha=0.8, color="tab:blue")
        ax.axhline(SHOOT_VELOCITY_THRESHOLD, color="gray", linewidth=0.6, linestyle="--", alpha=0.5)
        ax.set_ylabel("Velocity (rps)", fontsize=10)
        ax.set_title(label, fontsize=11, fontweight="bold")
        ax.grid(True, alpha=0.3)

        # Mark shots
        for s in shots:
            st = s["time"] - t_start
            ax.axvline(st, color="red", linewidth=0.6, alpha=0.5)
            ax.plot(st, s["dip_vel"], "rv", markersize=4, alpha=0.7)

    ax_r.set_xlabel("Match time (s)", fontsize=10)
    fig.suptitle("Shooter Flywheel Velocity — Shot Detection", fontsize=13, fontweight="bold")
    fig.tight_layout()
    return fig


def make_shot_detail_figure(left_data, shots, match, phase_label, phase_shots):
    """Zoomed velocity plot for a specific phase with annotated shots."""
    t_start = match["auto_start"]

    if not phase_shots:
        fig, ax = plt.subplots(figsize=(14, 5))
        ax.text(0.5, 0.5, f"No shots detected during {phase_label}",
                transform=ax.transAxes, fontsize=14, ha="center", va="center")
        ax.set_title(f"{phase_label} — Shot Detail", fontsize=12, fontweight="bold")
        return fig

    # Time window: a bit before first shot to a bit after last shot
    first_t = phase_shots[0]["dip_start_time"] - t_start - 1.0
    last_t = phase_shots[-1]["time"] - t_start + phase_shots[-1]["recovery_time"] + 1.0
    first_t = max(0, first_t)

    t = left_data["timestamp"] - t_start
    mask = (t >= first_t) & (t <= last_t)

    fig, (ax_v, ax_p) = plt.subplots(2, 1, figsize=(14, 7), sharex=True,
                                      gridspec_kw={"height_ratios": [3, 1]})

    # Velocity plot
    shade_match_phases(ax_v, match, t_start)
    shade_low_voltage(ax_v, t[mask], left_data["supply_voltage"][mask])
    ax_v.plot(t[mask], left_data["velocity"][mask], linewidth=0.6, color="tab:blue", alpha=0.9)
    ax_v.axhline(SHOOT_VELOCITY_THRESHOLD, color="gray", linewidth=0.6, linestyle="--", alpha=0.5)

    for i, s in enumerate(phase_shots):
        st = s["time"] - t_start
        ax_v.axvline(st, color="red", linewidth=0.8, alpha=0.4)
        ax_v.plot(st, s["dip_vel"], "rv", markersize=6)
        ax_v.annotate(f"#{i+1}\n{s['dip_depth']:.0f}rps\n{s['recovery_time']*1000:.0f}ms",
                     xy=(st, s["dip_vel"]), xytext=(st + 0.15, s["dip_vel"] - 4),
                     fontsize=7, color="red", alpha=0.8)

    ax_v.set_ylabel("Velocity (rps)", fontsize=10)
    ax_v.set_title(f"{phase_label} — Shot Detail (Shooter Left)", fontsize=12, fontweight="bold")
    ax_v.grid(True, alpha=0.3)

    # Power plot
    power = left_data["supply_voltage"] * left_data["supply_current"]
    shade_match_phases(ax_p, match, t_start)
    shade_low_voltage(ax_p, t[mask], left_data["supply_voltage"][mask])
    ax_p.fill_between(t[mask], power[mask], alpha=0.4, color="tab:orange")
    ax_p.plot(t[mask], power[mask], linewidth=0.4, color="tab:orange", alpha=0.8)
    for s in phase_shots:
        ax_p.axvline(s["time"] - t_start, color="red", linewidth=0.8, alpha=0.4)
    ax_p.set_ylabel("Power (W)", fontsize=10)
    ax_p.set_xlabel("Match time (s)", fontsize=10)
    ax_p.grid(True, alpha=0.3)

    # Constrain x-axis to the shot window
    ax_v.set_xlim(first_t, last_t)

    fig.tight_layout()
    return fig


def make_stats_figure(shots, auto_shots, teleop_shots, match):
    """Summary stats page with bar charts and tables."""
    fig = plt.figure(figsize=(14, 8))

    # --- Shot count bar chart ---
    ax1 = fig.add_subplot(2, 2, 1)
    categories = ["Total", "Autonomous", "Teleop"]
    counts = [len(shots), len(auto_shots), len(teleop_shots)]
    colors = ["tab:gray", "tab:green", "tab:blue"]
    bars = ax1.bar(categories, counts, color=colors, alpha=0.8)
    for bar, count in zip(bars, counts):
        ax1.text(bar.get_x() + bar.get_width() / 2, bar.get_height() + 0.2,
                str(count), ha="center", fontweight="bold", fontsize=12)
    ax1.set_ylabel("Shot Count")
    ax1.set_title("Shots Fired", fontweight="bold")
    ax1.grid(True, axis="y", alpha=0.3)

    # --- Recovery time box plot ---
    ax2 = fig.add_subplot(2, 2, 2)
    recovery_data = []
    recovery_labels = []
    if auto_shots:
        recovery_data.append([s["recovery_time"] * 1000 for s in auto_shots])
        recovery_labels.append("Auto")
    if teleop_shots:
        recovery_data.append([s["recovery_time"] * 1000 for s in teleop_shots])
        recovery_labels.append("Teleop")
    if recovery_data:
        bp = ax2.boxplot(recovery_data, tick_labels=recovery_labels, patch_artist=True)
        box_colors = []
        if auto_shots:
            box_colors.append("tab:green")
        if teleop_shots:
            box_colors.append("tab:blue")
        for patch, c in zip(bp["boxes"], box_colors):
            patch.set_facecolor(c)
            patch.set_alpha(0.5)
    ax2.set_ylabel("Recovery Time (ms)")
    ax2.set_title("Recovery Time Distribution", fontweight="bold")
    ax2.grid(True, axis="y", alpha=0.3)

    # --- Dip depth box plot ---
    ax3 = fig.add_subplot(2, 2, 3)
    dip_data = []
    dip_labels = []
    if auto_shots:
        dip_data.append([s["dip_depth"] for s in auto_shots])
        dip_labels.append("Auto")
    if teleop_shots:
        dip_data.append([s["dip_depth"] for s in teleop_shots])
        dip_labels.append("Teleop")
    if dip_data:
        bp2 = ax3.boxplot(dip_data, tick_labels=dip_labels, patch_artist=True)
        box_colors2 = []
        if auto_shots:
            box_colors2.append("tab:green")
        if teleop_shots:
            box_colors2.append("tab:blue")
        for patch, c in zip(bp2["boxes"], box_colors2):
            patch.set_facecolor(c)
            patch.set_alpha(0.5)
    ax3.set_ylabel("Velocity Drop (rps)")
    ax3.set_title("Shot Dip Depth", fontweight="bold")
    ax3.grid(True, axis="y", alpha=0.3)

    # --- Fire rate timeline ---
    ax4 = fig.add_subplot(2, 2, 4)
    t_start = match["auto_start"]
    if len(shots) > 1:
        shot_times = [s["time"] - t_start for s in shots]
        intervals = [shot_times[i+1] - shot_times[i] for i in range(len(shot_times)-1)]
        rates = [1.0 / iv if iv > 0 else 0 for iv in intervals]
        mid_times = [(shot_times[i] + shot_times[i+1]) / 2 for i in range(len(shot_times)-1)]
        shot_colors = []
        for mt in mid_times:
            if mt + t_start <= match["auto_end"]:
                shot_colors.append("tab:green")
            else:
                shot_colors.append("tab:blue")
        ax4.bar(mid_times, rates, width=0.3, color=shot_colors, alpha=0.8)
        ax4.set_ylabel("Fire Rate (shots/s)")
        ax4.set_xlabel("Match Time (s)")
    ax4.set_title("Instantaneous Fire Rate", fontweight="bold")
    ax4.grid(True, axis="y", alpha=0.3)

    fig.suptitle("Shooter Performance Summary", fontsize=14, fontweight="bold")
    fig.tight_layout()
    return fig


def fig_to_png_bytes(fig, dpi=150):
    buf = BytesIO()
    fig.savefig(buf, format="png", dpi=dpi, bbox_inches="tight")
    buf.seek(0)
    return buf


def build_pdf(title, match, shots, auto_shots, teleop_shots, figure_pngs, pdf_path):
    """Build a PDF report with clickable TOC."""
    pdf = FPDF(orientation="L", unit="mm", format="letter")
    pdf.set_auto_page_break(auto=False)

    # Load Unicode font
    system_fonts = [
        "/System/Library/Fonts/Helvetica.ttc",
        "/System/Library/Fonts/Supplemental/Arial Unicode.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    ]
    font_name = "Helvetica"
    logging.getLogger("fpdf").setLevel(logging.ERROR)
    logging.getLogger("fontTools").setLevel(logging.ERROR)
    _orig_stderr = sys.stderr
    sys.stderr = open(os.devnull, "w")
    try:
        for font_path in system_fonts:
            if os.path.exists(font_path):
                pdf.add_font("sysfont", style="", fname=font_path)
                pdf.add_font("sysfont", style="B", fname=font_path)
                font_name = "sysfont"
                break
    finally:
        sys.stderr.close()
        sys.stderr = _orig_stderr

    page_w = pdf.w
    page_h = pdf.h

    # -- Title page --
    pdf.add_page()
    pdf.set_font(font_name, "B", 28)
    pdf.set_y(page_h * 0.22)
    pdf.cell(w=0, h=12, text=title, align="C", new_x="LMARGIN", new_y="NEXT")

    pdf.ln(8)
    pdf.set_font(font_name, "", 13)
    pdf.set_text_color(80, 80, 80)

    for line in [
        f"Auto: {match['auto_start']:.1f}s - {match['auto_end']:.1f}s ({match['auto_duration']:.1f}s)"
        f"   |   Teleop: {match['teleop_start']:.1f}s - {match['match_end']:.1f}s ({match['teleop_duration']:.1f}s)",
        "",
        f"Total shots: {len(shots)}   |   Auto: {len(auto_shots)}   |   Teleop: {len(teleop_shots)}",
    ]:
        pdf.cell(w=0, h=8, text=line, align="C", new_x="LMARGIN", new_y="NEXT")

    if shots:
        pdf.ln(4)
        dips = [s["dip_depth"] for s in shots]
        recs = [s["recovery_time"] * 1000 for s in shots]
        intervals = [shots[i+1]["time"] - shots[i]["time"] for i in range(len(shots)-1)]
        stats_lines = [
            f"Avg dip depth: {np.mean(dips):.1f} rps   |   Avg recovery: {np.mean(recs):.0f} ms",
        ]
        if intervals:
            stats_lines.append(f"Avg shot interval: {np.mean(intervals)*1000:.0f} ms   |   "
                             f"Peak fire rate: {1/min(intervals):.1f} shots/s")
        for line in stats_lines:
            pdf.cell(w=0, h=8, text=line, align="C", new_x="LMARGIN", new_y="NEXT")

    pdf.ln(10)
    pdf.set_font(font_name, "", 11)
    for color, label in [
        ((144, 238, 144), "Autonomous phase"),
        ((173, 216, 230), "Teleop phase"),
        ((255, 180, 180), "Battery voltage < 7V"),
        ((255, 100, 100), "Shot detected"),
    ]:
        x_swatch = page_w * 0.38
        y_cur = pdf.get_y()
        pdf.set_fill_color(*color)
        pdf.rect(x_swatch, y_cur, 10, 5, style="F")
        pdf.set_xy(x_swatch + 14, y_cur)
        pdf.cell(w=80, h=5, text=label)
        pdf.ln(8)

    pdf.set_text_color(0, 0, 0)

    # -- Links --
    links = [pdf.add_link() for _ in figure_pngs]

    # -- TOC page --
    pdf.add_page()
    pdf.set_font(font_name, "B", 20)
    pdf.cell(w=0, h=12, text="Table of Contents", align="C", new_x="LMARGIN", new_y="NEXT")
    pdf.ln(6)

    pdf.set_font(font_name, "", 12)
    for i, (label, _) in enumerate(figure_pngs):
        page_num = i + 3
        y_cur = pdf.get_y()
        pdf.set_x(25)
        pdf.cell(w=page_w - 80, h=7, text=label, link=links[i])
        pdf.set_xy(page_w - 35, y_cur)
        pdf.cell(w=20, h=7, text=str(page_num), align="R", link=links[i])
        pdf.set_draw_color(180, 180, 180)
        dot_y = y_cur + 5.5
        pdf.set_dash_pattern(dash=1, gap=2)
        pdf.line(25, dot_y, page_w - 38, dot_y)
        pdf.set_dash_pattern()
        pdf.ln(8)

    # -- Figure pages --
    margin = 6
    for i, (label, png_buf) in enumerate(figure_pngs):
        pdf.add_page()
        pdf.set_link(links[i])
        pdf.image(png_buf, x=margin, y=margin,
                  w=page_w - 2 * margin, h=page_h - 2 * margin, keep_aspect_ratio=True)

    pdf.output(pdf_path)
    print(f"PDF report: {pdf_path}")


def parse_args():
    parser = argparse.ArgumentParser(description="Analyze shooter flywheel performance.")
    parser.add_argument("--title", default="Shooter Analysis Report",
                        help="Report title (used on PDF title page)")
    parser.add_argument("--data", default="data", help="Directory containing CSV files")
    parser.add_argument("--names", default="motor_names.yaml", help="YAML motor name mapping")
    parser.add_argument("--output", default="plots", help="Output directory")
    return parser.parse_args()


def main():
    args = parse_args()

    # Load match timeline
    signals_path = os.path.join(args.data, "custom_signals.csv")
    sequences = find_match_sequences(signals_path)
    if not sequences:
        print("No match sequences found. Aborting.")
        sys.exit(1)
    match = sequences[0]

    # Load motor names
    motor_names = load_motor_names(args.names)

    # Load shooter data
    left_data = load_talon_data(os.path.join(args.data, "TalonFX-15.csv"))
    right_data = load_talon_data(os.path.join(args.data, "TalonFX-16.csv"))
    left_name = motor_names.get("TalonFX-15", "Shooter Left")
    right_name = motor_names.get("TalonFX-16", "Shooter Right")
    print(f"  Loaded {left_name}: {len(left_data['timestamp'])} samples")
    print(f"  Loaded {right_name}: {len(right_data['timestamp'])} samples")

    # Detect shots using the higher-sample-rate left motor
    shots = detect_shots(left_data["timestamp"], left_data["velocity"])
    auto_shots, teleop_shots = classify_shots(shots, match)

    # Print text report
    print_shot_report(shots, auto_shots, teleop_shots, match)

    # Generate figures
    os.makedirs(args.output, exist_ok=True)
    figure_pngs = []

    # 1. Velocity overview
    fig = make_velocity_overview(left_data, right_data, shots, match)
    fig.savefig(os.path.join(args.output, "shooter_velocity_overview.png"), dpi=150, bbox_inches="tight")
    figure_pngs.append(("Velocity Overview", fig_to_png_bytes(fig)))
    plt.close(fig)
    print("  Saved: shooter_velocity_overview.png")

    # 2. Stats summary
    fig = make_stats_figure(shots, auto_shots, teleop_shots, match)
    fig.savefig(os.path.join(args.output, "shooter_stats.png"), dpi=150, bbox_inches="tight")
    figure_pngs.append(("Performance Summary", fig_to_png_bytes(fig)))
    plt.close(fig)
    print("  Saved: shooter_stats.png")

    # 3. Auto shot detail
    fig = make_shot_detail_figure(left_data, shots, match, "Autonomous", auto_shots)
    fig.savefig(os.path.join(args.output, "shooter_auto_detail.png"), dpi=150, bbox_inches="tight")
    figure_pngs.append(("Autonomous Shot Detail", fig_to_png_bytes(fig)))
    plt.close(fig)
    print("  Saved: shooter_auto_detail.png")

    # 4. Teleop shot detail
    fig = make_shot_detail_figure(left_data, shots, match, "Teleop", teleop_shots)
    fig.savefig(os.path.join(args.output, "shooter_teleop_detail.png"), dpi=150, bbox_inches="tight")
    figure_pngs.append(("Teleop Shot Detail", fig_to_png_bytes(fig)))
    plt.close(fig)
    print("  Saved: shooter_teleop_detail.png")

    # Build PDF
    pdf_path = os.path.join(args.output, "shooter_analysis_report.pdf")
    build_pdf(args.title, match, shots, auto_shots, teleop_shots, figure_pngs, pdf_path)
    print(f"\nAll outputs saved to {args.output}/")


if __name__ == "__main__":
    main()
