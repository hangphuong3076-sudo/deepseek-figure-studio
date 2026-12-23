"""Independent NumPy + Matplotlib reference. Does not import the plugin."""

import csv
import os
import json
from pathlib import Path
import re
import sys

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np


def read(path):
    with path.open(encoding="utf-8-sig", newline="") as src:
        labels, *rows = csv.reader(src)
    return labels, np.asarray(rows, float).T


def run(case, left, right, out):
    labels, data = read(left)
    x = data[0]
    plt.rcParams.update(
        {
            "font.size": 7,
            "svg.fonttype": "none",
            "pdf.fonttype": 42,
            "lines.linewidth": 1,
            "svg.hashsalt": "pair-reference-v2",
            "legend.fontsize": 6.5,
        }
    )
    fig, (a, b) = plt.subplots(1, 2, figsize=(183 / 25.4, 86 / 25.4), layout="constrained")
    points = []
    if case == "her_raman":
        markers = ("o", "s", "^", "D")
        for index, (name, y) in enumerate(zip(labels[1:], data[1:])):
            a.plot(
                x,
                y,
                label=name,
                marker=markers[index % len(markers)],
                ms=2,
                markevery=max(1, len(x) // 20),
            )
            points.extend(["plot-a", name, u, v, None] for u, v in zip(x, y))
        a.set(xlabel=labels[0], ylabel="Current density (mA cm⁻²)", title="a   HER polarization")
        rows = []
        headers = []
        for line in right.read_text(encoding="utf-8-sig").splitlines():
            line = line.strip()
            if not line:
                continue
            if line.startswith(("#", ";", "//")) or (
                not rows and re.search("shift|intensity|cm|波数|强度", line, re.I)
            ):
                headers.append(line)
                continue
            rows.append([float(v) for v in re.split(r"[,;\s]+", line.partition("#")[0].strip())])
        w, y = np.asarray(rows).T
        points.extend(["plot-b", "", u, v, None] for u, v in rows)

        def peak(lo, hi):
            indices = np.flatnonzero((w >= lo) & (w <= hi))
            return indices[np.argmax(y[indices])]

        d, g = peak(1250, 1450), peak(1500, 1650)
        wings = ((1000 <= w) & (w <= 1200)) | ((1700 <= w) & (w <= 1900))
        base = np.polyval(np.polyfit(w[wings], y[wings], 1), w)
        metrics = dict(
            D=w[d],
            G=w[g],
            raw_ratio=y[d] / y[g],
            corrected_ratio=(y[d] - base[d]) / (y[g] - base[g]),
            headers=headers,
        )
        for lo, hi in ((1000, 1200), (1700, 1900)):
            b.axvspan(lo, hi, color="#f0f3f5", zorder=0)
        b.plot(w, y, label=f"Raw ID/IG = {metrics['raw_ratio']:.4f}")
        b.plot(w, base, ls="--", color="gray", label="Linear baseline")
        b.vlines(w[[d, g]], base[[d, g]], y[[d, g]], linestyles="dashed", color="#a94830", lw=0.7)
        b.set_xlim(w.min(), w.max())
        b.margins(y=0.20)
        b.legend(frameon=False, loc="upper left")
        for k, i in (("D", d), ("G", g)):
            b.annotate(
                f"{k} {w[i]:g}",
                (w[i], y[i]),
                xytext=(0, 6),
                textcoords="offset points",
                ha="center",
            )
        b.set(
            xlabel="Raman shift (cm⁻¹)",
            ylabel="Intensity (a.u.)",
            title=f"b   Raman   |   corrected ID/IG = {metrics['corrected_ratio']:.4f}",
        )
    else:
        groups = {}
        for label, y in zip(labels[1:], data[1:]):
            key = re.sub(r"[ _.-]+(?:(?:rep(?:licate)?|r)[ _.-]*)?\d+$", "", label, flags=re.I)
            groups.setdefault(key, []).append(y)
        # Assign once by group identity, since signals may be in a different column order.
        counts = {len(values) for values in groups.values()}
        if len(groups) != 2 or len(counts) != 1 or min(counts) < 2:
            raise ValueError("动力学需要两组、每组至少两列且相同数量的原始重复")
        colors = {name: f"C{i}" for i, name in enumerate(groups)}
        for index, (name, values) in enumerate(groups.items()):
            y = np.mean(values, axis=0)
            sd = np.std(values, axis=0, ddof=1)
            a.errorbar(
                x,
                y,
                yerr=sd,
                capsize=2,
                marker="o" if index == 0 else "s",
                ms=2,
                label=name,
                color=colors[name],
            )
            points.extend(["plot-a", name, u, v, e] for u, v, e in zip(x, y, sd))
        a.set(
            xlabel=labels[0],
            ylabel=os.environ["BENCH_RATE_LABEL"],
            title=f"a   Kinetics   |   mean ± SD (n = {next(iter(counts))})",
        )
        lab, signals = read(right)
        t = signals[0]
        order = t.argsort()
        tm = {}
        for name, y in zip(lab[1:], signals[1:]):
            if name not in colors:
                raise ValueError("两表样品组不一致")
            points.extend(["plot-b", name, u, v, None] for u, v in zip(t, y))
            z, v = t[order], y[order]
            rate = np.abs((v[2:] - v[:-2]) / (z[2:] - z[:-2]))
            idx = 1 + np.argmax(rate)
            tm[name] = z[idx]
            b.plot(t, y, color=colors[name], label=f"{name}   {tm[name]:g} °C")
            b.vlines(z[idx], min(0, y.min()), v[idx], color=colors[name], ls="--", lw=0.7)
            b.plot(z[idx], v[idx], "o", color=colors[name], ms=3)
        ref = os.environ["BENCH_REFERENCE_GROUP"]
        if len(tm) != 2 or ref not in tm or set(groups) != set(tm):
            raise ValueError("参照组或表格中的样品不匹配")
        other = next(k for k in tm if k != ref)
        metrics = dict(
            tm=tm,
            delta_tm=tm[other] - tm[ref],
            order=[other, ref],
            n={k: len(v) for k, v in groups.items()},
        )
        b.set(
            xlabel="Temperature (°C)",
            ylabel="Fluorescence (a.u.)",
            title=f"b   DSF   |   ΔTm ({other} − {ref}) = {metrics['delta_tm']:+.2f} °C",
        )
        b.legend(frameon=False)
    a.legend(frameon=False)
    # Remove wall-clock metadata and fix SVG identifiers for both renderers'
    # byte-repeatability test. Keep true timings in the benchmark log.
    for ext, metadata in (("svg", {"Date": None}), ("pdf", {"CreationDate": None}), ("png", {})):
        fig.savefig(out / ("figure." + ext), dpi=300, metadata=metadata)
    plt.close(fig)
    (out / "reference.json").write_text(
        json.dumps(dict(points=points, metrics=metrics), allow_nan=False), encoding="utf8"
    )


if __name__ == "__main__":
    run(sys.argv[1], *map(Path, sys.argv[2:]))
