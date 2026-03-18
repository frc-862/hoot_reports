#!/usr/bin/env python3
"""Generate power utilization visualizations for each TalonFX motor.

Reads trimmed CSV data from data/ and motor name mappings from motor_names.yaml.
Power is computed as SupplyVoltage * SupplyCurrent (watts).

Usage:
    python3 motor_power.py [--title "Match Title"] [--data data/] [--names motor_names.yaml] [--output plots/]
"""

import argparse
import csv
import glob
import logging
import os
import sys
import warnings

from io import BytesIO

from fpdf import FPDF
import matplotlib.pyplot as plt
import numpy as np
import yaml

from find_mode_sequence import find_match_sequences

LOW_VOLTAGE_THRESHOLD = 7.0  # volts


def load_motor_names(yaml_path="motor_names.yaml"):
    with open(yaml_path) as f:
        return yaml.safe_load(f)


def load_talon_data(filepath):
    """Load timestamp, SupplyVoltage, SupplyCurrent, and StatorCurrent from a TalonFX CSV."""
    timestamps = []
    supply_voltage = []
    supply_current = []
    stator_current = []

    with open(filepath, newline="") as f:
        reader = csv.DictReader(f)
        for row in reader:
            try:
                ts = float(row["timestamp"])
                sv = float(row["SupplyVoltage"]) if row["SupplyVoltage"] else None
                sc = float(row["SupplyCurrent"]) if row["SupplyCurrent"] else None
                st = float(row["StatorCurrent"]) if row["StatorCurrent"] else None
            except (ValueError, KeyError):
                continue
            if sv is not None and sc is not None:
                timestamps.append(ts)
                supply_voltage.append(sv)
                supply_current.append(sc)
                stator_current.append(st if st is not None else 0.0)

    return {
        "timestamp": np.array(timestamps),
        "supply_voltage": np.array(supply_voltage),
        "supply_current": np.array(supply_current),
        "stator_current": np.array(stator_current),
    }


def compute_power(data):
    """Compute power in watts: SupplyVoltage * SupplyCurrent."""
    return data["supply_voltage"] * data["supply_current"]


def shade_low_voltage(ax, t, voltage, threshold=LOW_VOLTAGE_THRESHOLD):
    """Shade time regions where voltage drops below threshold."""
    below = voltage < threshold
    if not np.any(below):
        return
    # Find contiguous runs of low voltage
    changes = np.diff(below.astype(int))
    starts = np.where(changes == 1)[0] + 1
    ends = np.where(changes == -1)[0] + 1
    # Handle edge cases where series starts or ends below threshold
    if below[0]:
        starts = np.concatenate(([0], starts))
    if below[-1]:
        ends = np.concatenate((ends, [len(below)]))
    for s, e in zip(starts, ends):
        ax.axvspan(t[s], t[min(e, len(t) - 1)], alpha=0.20, color="red", zorder=0)


def make_overview_figure(motors, match):
    """Create an overview figure with one power subplot per motor. Returns the figure."""
    n = len(motors)
    cols = 2
    rows = (n + cols - 1) // cols

    fig, axes = plt.subplots(rows, cols, figsize=(16, 2.5 * rows), sharex=True)
    axes = axes.flatten()

    t_start = match["auto_start"]
    t_auto_end = match["auto_end"]
    t_teleop_start = match["teleop_start"]
    t_end = match["match_end"]

    max_power = 0
    for _, _, data in motors:
        p = compute_power(data)
        if len(p) > 0:
            max_power = max(max_power, np.percentile(np.abs(p), 99.5))

    for i, (device_id, display_name, data) in enumerate(motors):
        ax = axes[i]
        t = data["timestamp"] - t_start
        power = compute_power(data)

        # Shade auto/teleop regions
        ax.axvspan(0, t_auto_end - t_start, alpha=0.08, color="green", label="Auto")
        ax.axvspan(t_teleop_start - t_start, t_end - t_start, alpha=0.08, color="blue", label="Teleop")

        # Shade low voltage
        shade_low_voltage(ax, t, data["supply_voltage"])

        ax.fill_between(t, power, alpha=0.4, linewidth=0)
        ax.plot(t, power, linewidth=0.5, alpha=0.8)

        ax.set_ylabel("W", fontsize=8)
        ax.set_ylim(-max_power * 0.1, max_power * 1.1)
        ax.set_title(f"{display_name}  ({device_id})", fontsize=9, fontweight="bold")
        ax.tick_params(labelsize=7)
        ax.grid(True, alpha=0.3)

        # Stats annotation
        avg_p = np.mean(np.abs(power))
        peak_p = np.max(np.abs(power))
        ax.text(
            0.98, 0.95,
            f"avg {avg_p:.0f}W  peak {peak_p:.0f}W",
            transform=ax.transAxes, fontsize=7,
            ha="right", va="top",
            bbox=dict(boxstyle="round,pad=0.2", facecolor="white", alpha=0.8),
        )

    # Hide unused axes
    for j in range(i + 1, len(axes)):
        axes[j].set_visible(False)

    # Shared x label on bottom row
    for ax in axes[n - cols : n]:
        ax.set_xlabel("Match time (s)", fontsize=8)

    fig.suptitle("Motor Power Utilization — Match Overview", fontsize=14, fontweight="bold", y=1.0)
    fig.tight_layout()
    return fig


def make_energy_ranking_figure(motors, match):
    """Create a horizontal bar chart of total energy usage per motor, sorted high to low."""
    t_start = match["auto_start"]
    t_auto_end = match["auto_end"]
    t_teleop_start = match["teleop_start"]

    entries = []
    for device_id, display_name, data in motors:
        power = compute_power(data)
        ts = data["timestamp"]

        total_kj = np.trapezoid(np.abs(power), ts) / 1000

        auto_mask = ts <= t_auto_end
        teleop_mask = ts >= t_teleop_start
        auto_kj = np.trapezoid(np.abs(power[auto_mask]), ts[auto_mask]) / 1000 if auto_mask.sum() > 1 else 0
        teleop_kj = np.trapezoid(np.abs(power[teleop_mask]), ts[teleop_mask]) / 1000 if teleop_mask.sum() > 1 else 0

        entries.append({
            "label": f"{display_name}\n({device_id})",
            "total_kj": total_kj,
            "auto_kj": auto_kj,
            "teleop_kj": teleop_kj,
        })

    entries.sort(key=lambda e: e["total_kj"], reverse=True)

    labels = [e["label"] for e in entries]
    auto_vals = [e["auto_kj"] for e in entries]
    teleop_vals = [e["teleop_kj"] for e in entries]

    y = np.arange(len(labels))
    bar_height = 0.6

    fig, ax = plt.subplots(figsize=(12, max(6, len(labels) * 0.55)))

    ax.barh(y, auto_vals, bar_height, label="Autonomous", color="tab:green", alpha=0.8)
    ax.barh(y, teleop_vals, bar_height, left=auto_vals, label="Teleop", color="tab:blue", alpha=0.8)

    for i, e in enumerate(entries):
        ax.text(e["total_kj"] + 0.1, i, f"{e['total_kj']:.2f} kJ", va="center", fontsize=9)

    ax.set_yticks(y)
    ax.set_yticklabels(labels, fontsize=9)
    ax.invert_yaxis()
    ax.set_xlabel("Total Energy (kJ)", fontsize=11)
    ax.set_title("Motor Energy Usage — Ranked by Total Consumption", fontsize=13, fontweight="bold")
    ax.legend(fontsize=10, loc="lower right")
    ax.grid(True, axis="x", alpha=0.3)

    x_max = max(e["total_kj"] for e in entries)
    ax.set_xlim(0, x_max * 1.15)

    fig.tight_layout()
    return fig


def make_detail_figure(device_id, display_name, data, match):
    """Create a detailed per-motor figure with voltage, current, and power."""
    t_start = match["auto_start"]
    t_auto_end = match["auto_end"]
    t_teleop_start = match["teleop_start"]
    t_end = match["match_end"]

    t = data["timestamp"] - t_start
    power = compute_power(data)

    fig, (ax_v, ax_c, ax_p) = plt.subplots(3, 1, figsize=(14, 8), sharex=True)

    for ax in (ax_v, ax_c, ax_p):
        ax.axvspan(0, t_auto_end - t_start, alpha=0.08, color="green")
        ax.axvspan(t_teleop_start - t_start, t_end - t_start, alpha=0.08, color="blue")
        shade_low_voltage(ax, t, data["supply_voltage"])
        ax.grid(True, alpha=0.3)
        ax.tick_params(labelsize=8)

    # Voltage
    ax_v.plot(t, data["supply_voltage"], linewidth=0.6, color="tab:orange")
    ax_v.axhline(LOW_VOLTAGE_THRESHOLD, color="red", linewidth=0.8, linestyle="--", alpha=0.6, label=f"{LOW_VOLTAGE_THRESHOLD}V threshold")
    ax_v.set_ylabel("Supply Voltage (V)", fontsize=9)
    ax_v.set_title(f"{display_name}  ({device_id}) — Detailed Power Breakdown", fontsize=12, fontweight="bold")
    ax_v.legend(fontsize=8, loc="lower right")

    # Current
    ax_c.plot(t, data["supply_current"], linewidth=0.5, color="tab:red", alpha=0.8, label="Supply")
    ax_c.plot(t, data["stator_current"], linewidth=0.5, color="tab:purple", alpha=0.6, label="Stator")
    ax_c.set_ylabel("Current (A)", fontsize=9)
    ax_c.legend(fontsize=8, loc="upper right")

    # Power
    ax_p.fill_between(t, power, alpha=0.4, color="tab:blue")
    ax_p.plot(t, power, linewidth=0.5, color="tab:blue", alpha=0.8)
    ax_p.set_ylabel("Power (W)", fontsize=9)
    ax_p.set_xlabel("Match time (s)", fontsize=9)

    # Stats box on power plot
    avg_p = np.mean(np.abs(power))
    peak_p = np.max(np.abs(power))
    total_energy = np.trapezoid(np.abs(power), data["timestamp"]) / 1000
    ax_p.text(
        0.98, 0.95,
        f"avg {avg_p:.1f}W  |  peak {peak_p:.1f}W  |  total {total_energy:.2f} kJ",
        transform=ax_p.transAxes, fontsize=9,
        ha="right", va="top",
        bbox=dict(boxstyle="round,pad=0.3", facecolor="white", alpha=0.8),
    )

    fig.tight_layout()
    return fig


def fig_to_png_bytes(fig, dpi=150):
    """Render a matplotlib figure to PNG bytes in memory."""
    buf = BytesIO()
    fig.savefig(buf, format="png", dpi=dpi, bbox_inches="tight")
    buf.seek(0)
    return buf


def build_pdf(title, match, motors, figure_pngs, pdf_path):
    """Build a PDF report with clickable TOC using fpdf2.

    figure_pngs is a list of (label, png_bytes) tuples.
    """
    pdf = FPDF(orientation="L", unit="mm", format="letter")
    pdf.set_auto_page_break(auto=False)

    # Use a system TTF font that supports Unicode.
    # Suppress noisy font-parsing warnings from fonttools/fpdf2.
    system_fonts = [
        "/System/Library/Fonts/Helvetica.ttc",
        "/System/Library/Fonts/Supplemental/Arial Unicode.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    ]
    font_name = "Helvetica"  # fallback to built-in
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
    pdf.set_font(font_name, "B", 32)
    pdf.set_y(page_h * 0.30)
    pdf.cell(w=0, h=15, text=title, align="C", new_x="LMARGIN", new_y="NEXT")

    pdf.set_font(font_name, "", 14)
    pdf.set_text_color(100, 100, 100)
    pdf.ln(12)
    for line in [
        f"Autonomous: {match['auto_start']:.1f}s - {match['auto_end']:.1f}s  ({match['auto_duration']:.1f}s)",
        f"Teleop: {match['teleop_start']:.1f}s - {match['match_end']:.1f}s  ({match['teleop_duration']:.1f}s)",
        f"Total match: {match['total_duration']:.1f}s",
    ]:
        pdf.cell(w=0, h=9, text=line, align="C", new_x="LMARGIN", new_y="NEXT")

    pdf.ln(16)
    pdf.set_font(font_name, "", 12)
    for color, label in [
        ((144, 238, 144), "Autonomous phase"),
        ((173, 216, 230), "Teleop phase"),
        ((255, 180, 180), "Battery voltage < 7V"),
    ]:
        x_swatch = page_w * 0.38
        y_cur = pdf.get_y()
        pdf.set_fill_color(*color)
        pdf.rect(x_swatch, y_cur, 12, 6, style="F")
        pdf.set_xy(x_swatch + 16, y_cur)
        pdf.cell(w=80, h=6, text=label)
        pdf.ln(10)

    pdf.set_text_color(0, 0, 0)

    # -- Create internal links for each figure page --
    # Pages: 1=title, 2=TOC, 3..N=figures
    links = []
    for _ in figure_pngs:
        links.append(pdf.add_link())

    # -- TOC page --
    pdf.add_page()
    pdf.set_font(font_name, "B", 22)
    pdf.cell(w=0, h=14, text="Table of Contents", align="C", new_x="LMARGIN", new_y="NEXT")
    pdf.ln(8)

    pdf.set_font(font_name, "", 13)
    for i, (label, _) in enumerate(figure_pngs):
        page_num = i + 3
        y_cur = pdf.get_y()

        # Clickable label
        pdf.set_x(25)
        pdf.cell(w=page_w - 80, h=8, text=label, link=links[i])

        # Page number on the right
        pdf.set_xy(page_w - 35, y_cur)
        pdf.cell(w=20, h=8, text=str(page_num), align="R", link=links[i])

        # Leader dots
        pdf.set_draw_color(180, 180, 180)
        dot_y = y_cur + 6.5
        pdf.set_dash_pattern(dash=1, gap=2)
        pdf.line(25, dot_y, page_w - 38, dot_y)
        pdf.set_dash_pattern()
        pdf.ln(9)

    # -- Figure pages --
    margin = 6
    for i, (label, png_buf) in enumerate(figure_pngs):
        pdf.add_page()
        pdf.set_link(links[i])  # anchor the link to this page

        # Place the image to fill the page with some margin
        pdf.image(png_buf, x=margin, y=margin,
                  w=page_w - 2 * margin, h=page_h - 2 * margin, keep_aspect_ratio=True)

    pdf.output(pdf_path)
    print(f"PDF report: {pdf_path}")


def parse_args():
    parser = argparse.ArgumentParser(description="Generate motor power visualizations.")
    parser.add_argument("--title", default="Motor Power Report",
                        help="Report title (used on PDF title page)")
    parser.add_argument("--data", default="data", help="Directory containing CSV files")
    parser.add_argument("--names", default="motor_names.yaml", help="YAML motor name mapping")
    parser.add_argument("--output", default="plots", help="Output directory for PNGs and PDF")
    return parser.parse_args()


def main():
    args = parse_args()
    data_dir = args.data
    names_file = args.names
    output_dir = args.output
    title = args.title

    # Load match timeline
    signals_path = os.path.join(data_dir, "custom_signals.csv")
    sequences = find_match_sequences(signals_path)
    if not sequences:
        print("No match sequences found. Aborting.")
        sys.exit(1)
    match = sequences[0]

    # Load motor names
    motor_names = load_motor_names(names_file)

    # Find and load all TalonFX CSVs
    talon_files = sorted(glob.glob(os.path.join(data_dir, "TalonFX-*.csv")))
    if not talon_files:
        print("No TalonFX CSV files found.")
        sys.exit(1)

    motors = []
    for filepath in talon_files:
        device_id = os.path.basename(filepath).replace(".csv", "")
        display_name = motor_names.get(device_id, device_id)
        data = load_talon_data(filepath)
        if len(data["timestamp"]) > 0:
            motors.append((device_id, display_name, data))
            print(f"  Loaded {device_id} ({display_name}): {len(data['timestamp'])} samples")

    # Create output directory
    os.makedirs(output_dir, exist_ok=True)

    # Generate figures and save PNGs + collect for PDF
    figure_pngs = []  # list of (label, BytesIO) for PDF

    overview_fig = make_overview_figure(motors, match)
    overview_png = os.path.join(output_dir, "motor_power_overview.png")
    overview_fig.savefig(overview_png, dpi=150, bbox_inches="tight")
    figure_pngs.append(("Motor Power Overview", fig_to_png_bytes(overview_fig)))
    print(f"Saved overview: {overview_png}")

    ranking_fig = make_energy_ranking_figure(motors, match)
    ranking_png = os.path.join(output_dir, "motor_energy_ranking.png")
    ranking_fig.savefig(ranking_png, dpi=150, bbox_inches="tight")
    figure_pngs.append(("Motor Energy Ranking", fig_to_png_bytes(ranking_fig)))
    print(f"Saved energy ranking: {ranking_png}")

    for device_id, display_name, data in motors:
        fig = make_detail_figure(device_id, display_name, data, match)
        png_path = os.path.join(output_dir, f"{device_id}_power.png")
        fig.savefig(png_path, dpi=150, bbox_inches="tight")
        figure_pngs.append((f"{display_name}  ({device_id})", fig_to_png_bytes(fig)))
        plt.close(fig)
        print(f"  Saved detail: {png_path}")

    plt.close("all")

    # Generate PDF report
    pdf_path = os.path.join(output_dir, "motor_power_report.pdf")
    build_pdf(title, match, motors, figure_pngs, pdf_path)
    print(f"All plots saved to {output_dir}/")


if __name__ == "__main__":
    main()
