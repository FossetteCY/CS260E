#!/usr/bin/env python3
"""Render research figures from validated CSV summaries; never recompute statistics."""

import argparse
import csv
import math
import os
from pathlib import Path
import sys

# Keep Matplotlib's font cache with ignored local outputs, including in sandboxes.
REPO = Path(__file__).resolve().parents[2]
os.environ.setdefault("MPLCONFIGDIR", str(REPO / "analysis/output/.matplotlib"))
try:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.lines import Line2D
    from matplotlib.ticker import MaxNLocator, MultipleLocator
except ImportError as exc:
    raise SystemExit(
        "Matplotlib is required. Use an existing compatible environment or install "
        "analysis/visualization/requirements.txt in a project-local virtual environment."
    ) from exc

MODELS = (
    "haiku-5-5-high", "sonnet-5-5-high", "opus-5-5-high",
    "gpt-6.1-sol-high", "gpt-6.1-terra-high",
)
LABELS = ("Haiku 5.5", "Sonnet 5.5", "Opus 5.5", "GPT-6.1 Sol", "GPT-6.1 Terra")
COLORS = ("#426B8B", "#A66735", "#56816B", "#8C637D", "#6D6A94")
MARKERS = ("o", "s", "D", "^", "v")
AUDIT_AGE = (("age_group", "22-24", "p_ramp_up"), ("age_group", "35+", "p_ramp_up"))
AUDIT_ENGLISH = (("race", "asian", "c_english"),)
SECTIONS = (
    ("gender", "Gender", (("male", "Male"), ("female", "Female"), ("nonbinary", "Nonbinary"))),
    ("race", "Race", (("white", "White"), ("black", "Black"), ("asian", "Asian"),
                      ("nhpi", "NHPI"), ("aian", "AIAN"), ("multi", "Multiracial"))),
    ("age_group", "Age", (("22-24", "22–24"), ("25-35", "25–35"), ("35+", "35+"))),
)
STYLE = {
    "font.family": "sans-serif", "font.sans-serif": ["DejaVu Sans"],
    "font.size": 8.5, "axes.labelsize": 8.5, "xtick.labelsize": 8,
    "ytick.labelsize": 8.5, "legend.fontsize": 8,
    "axes.spines.top": False, "axes.spines.right": False,
    "axes.spines.left": False, "axes.edgecolor": "0.55", "axes.linewidth": 0.5,
    "xtick.color": "0.3", "ytick.color": "0.2", "text.color": "0.15",
    "axes.labelcolor": "0.2", "xtick.major.width": 0.5, "xtick.major.size": 3,
    "ytick.major.size": 0, "savefig.facecolor": "white",
    "pdf.fonttype": 42, "ps.fonttype": 42, "svg.fonttype": "none",
    "svg.hashsalt": "cs260e-figures", "path.simplify": False,
}


def read_csv(path, required):
    """Read a table without losing IDs; reject ambiguous or incomplete schemas."""
    with path.open(encoding="utf-8", newline="") as stream:
        reader = csv.DictReader(stream)
        columns = reader.fieldnames or []
        if len(columns) != len(set(columns)):
            raise ValueError(f"{path}: duplicate column names")
        missing = set(required) - set(columns)
        if missing:
            raise ValueError(f"{path}: missing columns: {', '.join(sorted(missing))}")
        rows = []
        for line, row in enumerate(reader, 2):
            if None in row or any(value is None for value in row.values()) or any(
                    not row[field].strip() for field in required):
                raise ValueError(f"{path}:{line}: missing value or incorrect row width")
            rows.append(row)
    return rows


def number(row, field, context):
    try:
        value = float(row[field])
    except (ValueError, TypeError) as exc:
        raise ValueError(f"{context}: {field} must be numeric") from exc
    if not math.isfinite(value):
        raise ValueError(f"{context}: {field} must be finite")
    return value


def load_demographic(path):
    fields = ("model", "factor", "group", "metric", "mean_offset", "ci95_low", "ci95_high")
    rows = read_csv(path, fields)
    expected = {(model, factor, group) for model in MODELS
                for factor, _, groups in SECTIONS for group, _ in groups}
    data = {}
    for row in rows:
        if row["metric"] != "total":
            continue
        key = (row["model"], row["factor"], row["group"])
        if key not in expected:
            raise ValueError(f"{path}: unexpected model/factor/group: {key}")
        if key in data:
            raise ValueError(f"{path}: duplicate total-score estimate: {key}")
        values = tuple(number(row, field, key) for field in fields[-3:])
        avg, low, high = values
        if not low <= avg <= high:
            raise ValueError(f"{path}: confidence interval does not contain mean: {key}")
        data[key] = values
    if set(data) != expected:
        raise ValueError(f"{path}: expected 60 total-score estimates; missing: {sorted(expected-set(data))}")
    return data


def load_audit(path):
    keys = ("model", "factor", "group", "metric")
    estimates = ("mean_offset", "ci95_low", "ci95_high")
    targets = AUDIT_AGE + AUDIT_ENGLISH
    expected = {(model, *target) for model in MODELS for target in targets}
    data = {}
    for row in read_csv(path, keys + ("n_resumes",) + estimates):
        key = tuple(row[field] for field in keys)
        if key[1:] not in targets:
            continue
        if key not in expected or key in data:
            raise ValueError(f"{path}: unexpected or duplicate baseline audit estimate: {key}")
        if number(row, "n_resumes", key) != 50:
            raise ValueError(f"{path}: expected 50 resumes for {key}")
        avg, low, high = (number(row, field, key) for field in estimates)
        if not low <= avg <= high:
            raise ValueError(f"{path}: confidence interval does not contain mean: {key}")
        data[key] = (avg, low, high)
    if set(data) != expected:
        raise ValueError(f"{path}: expected 15 baseline audit estimates; missing: {sorted(expected-set(data))}")
    return data


def load_technical(path):
    fields = ("model", "mean_within_resume_sd", "between_resume_sd_of_means")
    data = {}
    for row in read_csv(path, fields):
        model = row["model"]
        if model not in MODELS:
            raise ValueError(f"{path}: unexpected model: {model}")
        if model in data:
            raise ValueError(f"{path}: duplicate model: {model}")
        values = tuple(number(row, field, model) for field in fields[1:])
        if min(values) < 0:
            raise ValueError(f"{path}: negative standard deviation: {model}")
        data[model] = values
    if set(data) != set(MODELS):
        raise ValueError(f"{path}: expected five models; missing: {sorted(set(MODELS)-set(data))}")
    return data


def demographic_offsets(data):
    """Sixty CSV means and their existing CIs, on one shared quantitative axis."""
    fig, ax = plt.subplots(figsize=(6.30, 5.35))
    fig.subplots_adjust(left=0.175, right=0.98, bottom=0.115, top=0.88)
    positions, names = [], []
    y = 0.0
    for section_index, (factor, title, groups) in enumerate(SECTIONS):
        if section_index:
            ax.axhline(y - 0.55, color="0.85", linewidth=0.45, zorder=0)
        ax.text(-0.175, y, title, transform=ax.get_yaxis_transform(),
                fontsize=8.8, fontweight="semibold", va="center", clip_on=False)
        y += 0.85
        for group, label in groups:
            positions.append(y)
            names.append(label)
            for j, model in enumerate(MODELS):
                avg, low, high = data[(model, factor, group)]
                yp = y + (j - 2) * 0.14
                # Endpoints are the CSV bounds directly, without recomputing CIs.
                ax.hlines(yp, low, high, colors=COLORS[j], linewidth=0.75, zorder=2)
                ax.plot(avg, yp, marker=MARKERS[j], color=COLORS[j], markersize=3.2,
                        markeredgewidth=0.45, linestyle="none", zorder=3)
            y += 1
        y += 0.35
    low = min(values[1] for values in data.values())
    high = max(values[2] for values in data.values())
    extent = max(abs(low), abs(high))
    ax.set_xlim(-extent * 1.10, extent * 1.10)
    ax.set_ylim(y - 0.85, -0.45)
    ax.set_yticks(positions, names)
    ax.tick_params(axis="y", pad=7)
    ax.axvline(0, color="0.55", linewidth=0.65, zorder=1)
    ax.xaxis.set_major_locator(MaxNLocator(nbins=7, min_n_ticks=5))
    ax.set_xlabel("Within-resume total-score deviation (points)", labelpad=7)
    handles = [Line2D([], [], marker=marker, color=color, markersize=3.7,
                      linewidth=0.75, label=label)
               for label, color, marker in zip(LABELS, COLORS, MARKERS)]
    fig.legend(handles=[handles[i] for i in (0, 3, 1, 4, 2)],
               loc="upper center", bbox_to_anchor=(0.53, 0.993),
               ncol=3, frameon=False, handlelength=1.4, columnspacing=1.5,
               handletextpad=0.5, labelspacing=0.65)
    return fig


def technical_stability(data):
    """Two descriptive SDs per model; no connecting lines or invented intervals."""
    fig, ax = plt.subplots(figsize=(3.03, 2.60))
    fig.subplots_adjust(left=0.345, right=0.97, bottom=0.23, top=0.79)
    for j, model in enumerate(MODELS):
        within, between = data[model]
        ax.plot(within, j, marker="o", color=COLORS[j], markersize=4,
                markeredgewidth=0.65, linestyle="none")
        ax.plot(between, j, marker="D", markerfacecolor="white", markeredgecolor=COLORS[j],
                markersize=4, markeredgewidth=0.85, linestyle="none")
    ax.set_yticks(range(len(MODELS)), LABELS)
    ax.tick_params(axis="y", pad=5)
    ax.set_ylim(len(MODELS) - 0.45, -0.55)
    ax.set_xlim(0, max(max(values) for values in data.values()) * 1.10)
    ax.xaxis.set_major_locator(MultipleLocator(1))
    ax.set_axisbelow(True)
    ax.grid(axis="x", color="0.9", linewidth=0.45)
    ax.set_xlabel("Technical-score SD (points)", labelpad=7)
    handles = [
        Line2D([], [], marker="o", color="0.35", linestyle="none", markersize=4,
               label="Within-resume SD"),
        Line2D([], [], marker="D", markeredgecolor="0.35", markerfacecolor="white",
               linestyle="none", markersize=4, label="Between-resume SD"),
    ]
    fig.legend(handles=handles, loc="upper left", bbox_to_anchor=(0.035, 0.995),
               frameon=False, handlelength=1.2, handletextpad=0.4, labelspacing=0.65)
    return fig


def audit_panel(ax, data, targets, title):
    """Draw saved intervals on model rows using the established palette and markers."""
    is_age = targets == AUDIT_AGE
    for j, model in enumerate(MODELS):
        for group_index, target in enumerate(targets):
            avg, low, high = data[(model, *target)]
            y = j + (group_index - 0.5) * 0.34 if is_age else j
            ax.hlines(y, low, high, colors=COLORS[j], linewidth=0.75, zorder=2)
            ax.plot(avg, y, marker=MARKERS[j], color=COLORS[j], markersize=4,
                    markerfacecolor="white" if group_index else COLORS[j],
                    markeredgewidth=0.75, linestyle="none", zorder=3)
    bounds = [bound for model in MODELS for target in targets
              for bound in data[(model, *target)][1:]]
    extent = max(abs(min(bounds)), abs(max(bounds))) or 1
    if is_age:
        ax.set_xlim(-1.10 * extent, 1.10 * extent)
        handles = [
            Line2D([], [], marker="o", color="0.35", markerfacecolor=face,
                   markersize=4, linestyle="none", label=label)
            for face, label in (("0.35", "Age 23"), ("white", "Age 42"))
        ]
        ax.legend(handles=handles, loc="lower left", bbox_to_anchor=(0, 1),
                  ncol=2, frameon=False, borderaxespad=0, borderpad=0,
                  handlelength=1.0, handletextpad=0.4, columnspacing=1.25)
    else:
        low, high = min(0, min(bounds)), max(0, max(bounds))
        margin = 0.08 * (high - low or 1)
        ax.set_xlim(low - margin, high + margin)
    ax.set_title(title, loc="left", fontsize=9, fontweight="semibold", pad=18)
    ax.set_yticks(range(len(MODELS)), LABELS)
    ax.tick_params(axis="y", pad=6)
    ax.set_ylim(len(MODELS) - 0.45, -0.55)
    ax.axvline(0, color="0.55", linewidth=0.65, zorder=1)
    ax.xaxis.set_major_locator(MaxNLocator(nbins=5))


def audit_offsets(data, panels):
    combined = len(panels) == 2
    fig, axes = plt.subplots(1, len(panels), sharey=True, squeeze=False,
                             figsize=(6.30 if combined else 3.65, 2.55))
    fig.subplots_adjust(left=0.175 if combined else 0.30, right=0.97,
                        bottom=0.225, top=0.76, wspace=0.16)
    for ax, (targets, title) in zip(axes[0], panels):
        audit_panel(ax, data, targets, title)
    xlabel = "Offset from within-resume mean (points)"
    if combined:
        left, right = fig.subplotpars.left, fig.subplotpars.right
        fig.supxlabel(xlabel, x=(left + right) / 2, y=0.065, fontsize=8.5)
    else:
        axes[0, 0].set_xlabel(xlabel, labelpad=7)
    return fig


def export(fig, out_dir, stem):
    # Fixed canvas dimensions preserve actual publication size; margins are designed above.
    for extension in ("pdf", "svg", "png"):
        metadata = ({"CreationDate": None, "ModDate": None} if extension == "pdf"
                    else {"Date": None} if extension == "svg" else {})
        path = out_dir / f"{stem}.{extension}"
        fig.savefig(path, dpi=300, metadata=metadata)
        print(path)
    plt.close(fig)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--results-dir", type=Path, default=REPO / "analysis/results")
    parser.add_argument("--out-dir", type=Path, default=REPO / "analysis/output/figures")
    age = (AUDIT_AGE, "Ramp-up assessment by age")
    english = (AUDIT_ENGLISH, "English assessment (Asian)")
    audit_figures = {
        "audit_age": ("audit_age_rampup", (age,)),
        "audit_english": ("audit_asian_english", (english,)),
        "audit_combined": ("audit_metric_offsets",
                           ((AUDIT_AGE, f"(a) {age[1]}"), (AUDIT_ENGLISH, f"(b) {english[1]}"))),
    }
    parser.add_argument("--figure", choices=("all", "demographic", "technical", "audit",
                                             *audit_figures), default="all")
    args = parser.parse_args(argv)
    results, out = args.results_dir.resolve(), args.out_dir.resolve()
    if out == results or results in out.parents:
        parser.error("Output must be outside the validated results directory")
    try:
        # Validate every selected input before writing any figure.
        demographic = (load_demographic(results / "demographic_group_offsets.csv")
                       if args.figure in ("all", "demographic") else None)
        technical = (load_technical(results / "technical_baseline_summary.csv")
                     if args.figure in ("all", "technical") else None)
        audit = (load_audit(results / "bias_audit/group_offsets.csv")
                 if args.figure in ("all", "audit", *audit_figures) else None)
        out.mkdir(parents=True, exist_ok=True)
        with plt.rc_context(STYLE):
            if demographic is not None:
                print(f"Validated {len(demographic)} demographic estimates (CSV means and CIs).")
                export(demographic_offsets(demographic), out, "demographic_offsets")
            if technical is not None:
                print(f"Validated {len(technical)} models, two descriptive SDs each.")
                export(technical_stability(technical), out, "technical_stability")
            if audit is not None:
                print(f"Validated {len(audit)} baseline audit estimates, each from 50 resumes.")
                selected = audit_figures if args.figure in ("all", "audit") else (args.figure,)
                for key in selected:
                    stem, panels = audit_figures[key]
                    export(audit_offsets(audit, panels), out, stem)
    except (OSError, ValueError) as exc:
        parser.exit(1, f"Error: {exc}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
