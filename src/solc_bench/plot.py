"""Optional seaborn plots of comparison results: boxplot + per-sample scatter."""

from pathlib import Path

_DEPS_HINT = (
    "plotting requires the 'plot' extra; install with: "
    "pip install 'solc-bench[plot]' (or: pip install seaborn)"
)

# Boxplot whiskers extend to the full range so every sample sits inside the
# whiskers; the strip overlay shows every individual measurement.
_WHIS = (0, 100)
_BOX_KW = dict(showfliers=False, whis=_WHIS, width=0.6)
_STRIP_KW = dict(
    palette="dark:k", dodge=True, size=3.5, alpha=0.7, jitter=0.15, legend=False
)


def _import_deps():
    try:
        import matplotlib

        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        import seaborn as sns
    except ImportError as exc:
        raise RuntimeError(f"{_DEPS_HINT} ({exc})") from exc
    return sns, plt


def _samples(result, metric):
    stats = result.metrics.get(metric)
    return list(stats.values) if stats else []


def _median(result, metric):
    stats = result.metrics.get(metric)
    return stats.median if stats else None


def _rel_pct(samples, reference):
    """Convert samples to % change vs `reference` (the per-group baseline median)."""
    if reference is None or reference <= 0:
        return []
    return [(s - reference) / reference * 100.0 for s in samples]


def _rotate_xticks(ax, n_labels):
    if n_labels <= 1:
        return
    for label in ax.get_xticklabels():
        label.set_rotation(30)
        label.set_ha("right")


def _append(data, **kwargs):
    for key, value in kwargs.items():
        data[key].append(value)


def _draw_panel(sns, ax, d, hue, hue_order, palette, n_bench):
    sns.boxplot(
        data=d, x="benchmark", y="value", hue=hue,
        hue_order=hue_order, palette=palette, ax=ax, **_BOX_KW,
    )
    sns.stripplot(
        data=d, x="benchmark", y="value", hue=hue,
        hue_order=hue_order, ax=ax, **_STRIP_KW,
    )
    ax.axhline(0, color="0.4", linewidth=0.8, linestyle="--", zorder=0)
    ax.set_xlabel("")
    _rotate_xticks(ax, n_bench)


def plot_cross_version(baseline, target, metrics, output_path):
    sns, plt = _import_deps()

    base_label = "baseline"
    tgt_label = "target"

    # data[pipeline][metric] = {"benchmark":[], "version":[], "value":[]}
    data = {}
    for name, pipelines in baseline.results.items():
        tgt_pipelines = target.results.get(name, {})
        for pipeline, base_result in pipelines.items():
            tgt_result = tgt_pipelines.get(pipeline)
            if tgt_result is None:
                continue
            for metric in metrics:
                ref = _median(base_result, metric)
                base_rel = _rel_pct(_samples(base_result, metric), ref)
                tgt_rel = _rel_pct(_samples(tgt_result, metric), ref)
                if not base_rel and not tgt_rel:
                    continue
                d = data.setdefault(pipeline, {}).setdefault(
                    metric, {"benchmark": [], "version": [], "value": []}
                )
                for v in base_rel:
                    _append(d, benchmark=name, version=base_label, value=v)
                for v in tgt_rel:
                    _append(d, benchmark=name, version=tgt_label, value=v)

    metrics_present = [m for m in metrics if any(m in data[p] for p in data)]
    if not metrics_present:
        raise ValueError(f"no samples for metrics {metrics!r}")

    pipes = sorted(data)
    n_bench = max(
        len(set(d["benchmark"]))
        for pipe in pipes
        for d in data[pipe].values()
    )
    width_per = max(4.0, 1.6 * n_bench + 2.0)
    height_per = 3.6

    sns.set_theme(style="whitegrid")
    fig, axes = plt.subplots(
        len(metrics_present), len(pipes),
        figsize=(width_per * len(pipes), height_per * len(metrics_present)),
        sharey="row", squeeze=False,
    )
    hue_order = [base_label, tgt_label]
    palette = sns.color_palette("Set2", n_colors=2)

    for row, metric in enumerate(metrics_present):
        for col, pipe in enumerate(pipes):
            ax = axes[row][col]
            d = data[pipe].get(metric)
            if d is None:
                ax.set_visible(False)
                continue
            _draw_panel(sns, ax, d, "version", hue_order, palette, n_bench)
            ax.set_ylabel(f"{metric}: % change" if col == 0 else "")
            ax.set_title(f"pipeline: {pipe}" if row == 0 else "")
            legend = ax.get_legend()
            if legend is not None:
                if row == 0 and col == len(pipes) - 1:
                    legend.set_title("")
                else:
                    legend.remove()

    fig.suptitle("relative to baseline median", y=1.0)
    fig.tight_layout()
    fig.savefig(output_path, dpi=120, bbox_inches="tight")
    plt.close(fig)
    return output_path, len(pipes), n_bench


def plot_cross_pipeline(
    ref_results, target_results, ref_pipeline, target_pipeline, metrics, output_path
):
    sns, plt = _import_deps()

    # data[metric] = {"benchmark":[], "pipeline":[], "value":[]}
    data = {}
    for name, pipelines in ref_results.results.items():
        ref_result = pipelines.get(ref_pipeline)
        tgt_result = target_results.results.get(name, {}).get(target_pipeline)
        if ref_result is None or tgt_result is None:
            continue
        for metric in metrics:
            ref = _median(ref_result, metric)
            ref_rel = _rel_pct(_samples(ref_result, metric), ref)
            tgt_rel = _rel_pct(_samples(tgt_result, metric), ref)
            if not ref_rel and not tgt_rel:
                continue
            d = data.setdefault(
                metric, {"benchmark": [], "pipeline": [], "value": []}
            )
            for v in ref_rel:
                _append(d, benchmark=name, pipeline=ref_pipeline, value=v)
            for v in tgt_rel:
                _append(d, benchmark=name, pipeline=target_pipeline, value=v)

    metrics_present = [m for m in metrics if m in data]
    if not metrics_present:
        raise ValueError(f"no samples for metrics {metrics!r}")

    n_bench = max(len(set(d["benchmark"])) for d in data.values())
    width = max(5.0, 1.6 * n_bench + 2.0)
    height_per = 3.6

    sns.set_theme(style="whitegrid")
    fig, axes = plt.subplots(
        len(metrics_present), 1,
        figsize=(width, height_per * len(metrics_present)),
        squeeze=False,
    )
    hue_order = [ref_pipeline, target_pipeline]
    palette = sns.color_palette("Set2", n_colors=2)

    for row, metric in enumerate(metrics_present):
        ax = axes[row][0]
        _draw_panel(sns, ax, data[metric], "pipeline", hue_order, palette, n_bench)
        ax.set_ylabel(f"{metric}: % change vs {ref_pipeline} median")
        legend = ax.get_legend()
        if legend is not None:
            if row == 0:
                legend.set_title("")
            else:
                legend.remove()

    suptitle = f"{target_pipeline} vs {ref_pipeline} (relative to {ref_pipeline} median)"
    if target_results.solc_version == ref_results.solc_version:
        suptitle += f" — {ref_results.solc_version}"
    else:
        suptitle += f"\n{target_results.solc_version} vs {ref_results.solc_version}"
    fig.suptitle(suptitle, y=1.0)
    fig.tight_layout()
    fig.savefig(output_path, dpi=120, bbox_inches="tight")
    plt.close(fig)
    return output_path, n_bench


# Validated for colorblind separation on a white surface.
_TREND_COLORS = ["#257de0", "#f47230", "#00b894", "#f2a600"]
_TREND_TEXT = "#1f1f1f"
_TREND_MUTED = "#6b6b6b"
_TREND_GRID = "#e7e7e7"


def plot_trend(labels, series, output_dir):
    """One PNG per metric: geomean Δ% vs the first run, a line per pipeline, the
    middle 50% of benchmarks shaded. Returns the written paths."""
    _, plt = _import_deps()

    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    pipelines = sorted({s.pipeline for s in series})
    n_colors = len(_TREND_COLORS)
    style = {
        p: (_TREND_COLORS[i % n_colors], ("-", "--", ":")[i // n_colors % 3])
        for i, p in enumerate(pipelines)
    }
    single = len(pipelines) == 1
    xs = list(range(len(labels)))

    paths = []
    for metric in dict.fromkeys(s.metric for s in series):
        fig, ax = plt.subplots(figsize=(max(6.0, 1.3 * len(labels) + 1.5), 4.5), dpi=150)
        for s in (s for s in series if s.metric == metric):
            c, linestyle = style[s.pipeline]
            ax.fill_between(xs, s.q1_pct, s.q3_pct, color=c, alpha=0.2, linewidth=0,
                            label="middle 50% of benchmarks" if single else None)
            ax.plot(xs, s.geomean_pct, color=c, linestyle=linestyle, linewidth=2,
                    marker="o", markersize=7,
                    label=f"geomean (n={s.n})" if single else f"{s.pipeline} (n={s.n})")
            if single:
                for x, y in zip(xs, s.geomean_pct):
                    ax.annotate(f"{y:+.1f}%", (x, y), textcoords="offset points", xytext=(0, 10),
                                ha="center", fontsize=9, color=_TREND_TEXT)
        ax.axhline(0, color=_TREND_MUTED, linewidth=1)
        ax.margins(y=0.15)
        ax.set_xticks(xs, labels)
        _rotate_xticks(ax, len(labels) if max(map(len, labels)) > 10 else 0)
        ax.set_ylabel(f"Δ% vs {labels[0]}", color=_TREND_TEXT)
        title = metric if single else f"{metric}  (band: middle 50% of benchmarks)"
        ax.set_title(f"{title}  [{pipelines[0]}]" if single else title, color=_TREND_TEXT, loc="left")
        ax.grid(axis="y", color=_TREND_GRID, linewidth=0.8)
        ax.set_axisbelow(True)
        for side in ("top", "right"):
            ax.spines[side].set_visible(False)
        for side in ("left", "bottom"):
            ax.spines[side].set_color(_TREND_GRID)
        ax.tick_params(colors=_TREND_MUTED)
        ax.legend(frameon=False, fontsize=9, loc="best")
        fig.tight_layout()
        path = output_dir / f"{metric}.png"
        fig.savefig(path)
        plt.close(fig)
        paths.append(path)
    return paths
