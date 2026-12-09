"""Figures for the paper: precision-recall curves, recall bars, scene overview and image crops."""
import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

COLORS = {"VV": "#4f6bf6", "VH": "#e0803e"}


def world_to_pixel(transform, x, y):
    """Map coordinates -> (column, row) for any affine transform."""
    det = transform.a * transform.e - transform.b * transform.d
    col = (transform.e * (x - transform.c) - transform.b * (y - transform.f)) / det
    row = (-transform.d * (x - transform.c) + transform.a * (y - transform.f)) / det
    return col, row


def _extent(transform, shape):
    h, w = shape
    left, top = transform.c, transform.f
    return (left, left + transform.a * w, top + transform.e * h, top)


def plot_overview_xy(db, transform, ours, ref, res, out_png, title):
    """Backscatter image with matched / ours-only / GFW-only detections. ours and ref are DataFrames with x, y."""
    lo, hi = np.nanpercentile(db, [2, 99.5])
    ours_tp = ours.iloc[res["pairs"]["ours_idx"].to_numpy()]
    ours_fp = ours.iloc[res["ours_only"]]
    ref_fn = ref.iloc[res["ref_only"]]
    fig, ax = plt.subplots(figsize=(10, 10))
    ax.imshow(db, cmap="gray", vmin=lo, vmax=hi, extent=_extent(transform, db.shape), origin="upper")
    ax.scatter(ours_tp["x"], ours_tp["y"], s=80, facecolors="none", edgecolors="lime", label=f"ours, matched to GFW ({len(ours_tp)})")
    ax.scatter(ours_fp["x"], ours_fp["y"], s=80, facecolors="none", edgecolors="red", label=f"ours only ({len(ours_fp)})")
    ax.scatter(ref_fn["x"], ref_fn["y"], s=90, marker="s", facecolors="none", edgecolors="cyan", label=f"GFW only ({len(ref_fn)})")
    ax.legend(loc="upper right")
    ax.set_title(title)
    ax.set_xlabel("Easting (m, UTM 35N)")
    ax.set_ylabel("Northing (m, UTM 35N)")
    fig.text(0.01, 0.01, "Contains modified Copernicus Sentinel data", fontsize=8)
    fig.savefig(out_png, dpi=150, bbox_inches="tight")
    plt.close(fig)


def _crop(db, col, row, half):
    r0, c0 = int(round(row)), int(round(col))
    pad = np.pad(db, half, mode="constant", constant_values=np.nan)
    return pad[r0:r0 + 2 * half + 1, c0:c0 + 2 * half + 1]


def plot_gallery(db, transform, ours, ref, res, out_png, title, half=30, per_row=6):
    """Small image crops of matched ships, ours-only detections and missed GFW vessels."""
    lo, hi = np.nanpercentile(db, [2, 99.8])
    groups = [
        ("Matched (ours + GFW)", ours.iloc[res["pairs"]["ours_idx"].to_numpy()], lambda r: f"{r['peak_db']:.0f} dB, {int(r['n_pixels'])} px"),
        ("Ours only", ours.iloc[res["ours_only"]], lambda r: f"{r['peak_db']:.0f} dB, {int(r['n_pixels'])} px"),
        ("GFW only (missed)", ref.iloc[res["ref_only"]], lambda r: f"{r['length_m']:.0f} m" if np.isfinite(r.get("length_m", np.nan)) else "GFW"),
    ]
    fig, axes = plt.subplots(len(groups), per_row, figsize=(2.1 * per_row, 2.4 * len(groups)), squeeze=False)
    for gi, (name, table, label) in enumerate(groups):
        for ci in range(per_row):
            ax = axes[gi][ci]
            ax.set_xticks([])
            ax.set_yticks([])
            if ci >= len(table):
                ax.axis("off")
                continue
            r = table.iloc[ci]
            col, row = world_to_pixel(transform, r["x"], r["y"])
            ax.imshow(_crop(db, col, row, half), cmap="gray", vmin=lo, vmax=hi)
            ax.set_title(label(r), fontsize=8)
            if ci == 0:
                ax.set_ylabel(name, fontsize=9)
        if len(table) == 0:
            axes[gi][0].axis("on")
            axes[gi][0].set_ylabel(name, fontsize=9)
            axes[gi][0].text(0.5, 0.5, "none", ha="center", va="center", transform=axes[gi][0].transAxes)
    fig.suptitle(title, fontsize=11)
    fig.text(0.01, 0.005, "Contains modified Copernicus Sentinel data", fontsize=7)
    fig.savefig(out_png, dpi=140, bbox_inches="tight")
    plt.close(fig)


def plot_pr(pooled, selected, out_png, title="Precision and recall as the threshold k changes"):
    """Left: precision-recall curve per band (labelled with k). Right: F1 against k."""
    fig, (a1, a2) = plt.subplots(1, 2, figsize=(11, 4.6))
    for pol in sorted(pooled["polarisation"].unique()):
        d = pooled[pooled["polarisation"] == pol].sort_values("k")
        c = COLORS.get(pol, None)
        a1.plot(d["recall"], d["precision"], "-o", color=c, label=pol, ms=4)
        for _, r in d.iloc[::2].iterrows():
            if np.isfinite(r["recall"]) and np.isfinite(r["precision"]):
                a1.annotate(f"{r['k']:g}", (r["recall"], r["precision"]), textcoords="offset points", xytext=(4, 4), fontsize=7, color=c)
        a2.plot(d["k"], d["f1"], "-o", color=c, label=pol, ms=4)
        if selected.get(pol) is not None:
            a2.axvline(selected[pol], color=c, ls="--", alpha=.5)
    a1.set_xlabel("Recall")
    a1.set_ylabel("Precision")
    a1.set_xlim(0, 1.02)
    a1.set_ylim(0, 1.02)
    a1.set_title("Precision-recall (labels: k)")
    a2.set_xlabel("Threshold k")
    a2.set_ylabel("F1")
    a2.set_ylim(0, 1.02)
    a2.set_title("F1 against k (dashed: chosen on tuning scenes)")
    for a in (a1, a2):
        a.grid(alpha=.25)
        a.legend()
    fig.suptitle(title)
    fig.savefig(out_png, dpi=150, bbox_inches="tight")
    plt.close(fig)


def plot_recall_bars(table, out_png, title):
    """Grouped bars: recall per group for each band."""
    groups = list(dict.fromkeys(table["group"].astype(str)))
    pols = sorted(table["polarisation"].unique())
    fig, ax = plt.subplots(figsize=(7.5, 4.2))
    width = 0.8 / max(len(pols), 1)
    for i, pol in enumerate(pols):
        d = table[table["polarisation"] == pol].set_index(table[table["polarisation"] == pol]["group"].astype(str))
        vals = [d["recall"].get(g, np.nan) for g in groups]
        ns = [int(d["n"].get(g, 0)) for g in groups]
        xs = np.arange(len(groups)) + i * width
        ax.bar(xs, [0 if np.isnan(v) else v for v in vals], width, color=COLORS.get(pol), label=pol)
        for x, v, n in zip(xs, vals, ns):
            ax.text(x, (0 if np.isnan(v) else v) + .02, f"n={n}", ha="center", fontsize=7)
    ax.set_xticks(np.arange(len(groups)) + width * (len(pols) - 1) / 2)
    ax.set_xticklabels(groups)
    ax.set_ylim(0, 1.15)
    ax.set_ylabel("Recall")
    ax.set_title(title)
    ax.legend()
    ax.grid(axis="y", alpha=.25)
    fig.savefig(out_png, dpi=150, bbox_inches="tight")
    plt.close(fig)