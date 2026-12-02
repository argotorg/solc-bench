"""How each metric moves across several result files, relative to the first."""

import re
import statistics
from collections import Counter
from dataclasses import dataclass

from solc_bench.metrics import ALL_METRICS
from solc_bench.results import ResultFile


@dataclass
class TrendSeries:
    """One metric of one pipeline across the runs, as Δ% vs the first run.

    Each list has one entry per run. `geomean_pct` weighs benchmarks equally;
    `q1_pct`/`q3_pct` bound the middle half of the per-benchmark deltas.
    """

    metric: str
    pipeline: str
    n: int
    geomean_pct: list[float]
    q1_pct: list[float]
    q3_pct: list[float]


def compute_trend(runs: list[ResultFile]) -> list[TrendSeries]:
    pipelines = sorted({p for run in runs for ps in run.results.values() for p in ps})
    series = []
    for metric in ALL_METRICS:
        for pipeline in pipelines:
            per_benchmark = []
            for benchmark in runs[0].results:
                means = [_mean(run, benchmark, pipeline, metric) for run in runs]
                # Ratios need a positive value in every run; e.g. a 0-byte runtime has none.
                if all(m is not None and m > 0 for m in means):
                    per_benchmark.append(means)
            if not per_benchmark:
                continue
            ratios = [[means[i] / means[0] for means in per_benchmark] for i in range(len(runs))]
            quartiles = [_quartiles(r) for r in ratios]
            series.append(TrendSeries(
                metric=metric,
                pipeline=pipeline,
                n=len(per_benchmark),
                geomean_pct=[_pct(statistics.geometric_mean(r)) for r in ratios],
                q1_pct=[_pct(q1) for q1, _ in quartiles],
                q3_pct=[_pct(q3) for _, q3 in quartiles],
            ))
    return series


def missing_benchmarks(runs: list[ResultFile]) -> list[list[tuple[str, str]]]:
    """Per run, the (benchmark, pipeline) pairs another run has and it lacks."""
    held = [{(b, p) for b, pipelines in run.results.items() for p in pipelines} for run in runs]
    everything = set().union(*held)
    return [sorted(everything - h) for h in held]


def missing_metrics(runs: list[ResultFile]) -> list[dict[tuple[str, str], int]]:
    """Per run, {(metric, pipeline): benchmark count} for metrics another run has
    on a (benchmark, pipeline) this run also has, but this run lacks."""
    held = [
        {(b, p, m) for b, pipelines in run.results.items() for p, r in pipelines.items() for m in r.metrics}
        for run in runs
    ]
    everything = set().union(*held)
    return [
        dict(sorted(Counter(
            (m, p) for b, p, m in everything - h if p in run.results.get(b, {})
        ).items()))
        for run, h in zip(runs, held)
    ]


def run_labels(runs: list[ResultFile]) -> list[str]:
    """Short labels from each run's solc version, with the commit added where versions repeat."""
    labels = [_short_version(run.solc_version) for run in runs]
    counts = Counter(labels)
    labels = [
        f"{label}@{commit}" if counts[label] > 1 and (commit := _commit(run.solc_version)) else label
        for label, run in zip(labels, runs)
    ]
    counts = Counter(labels)
    for label in (label for label, count in counts.items() if count > 1):
        versions = sorted({run.solc_version for l, run in zip(labels, runs) if l == label})
        if len(versions) > 1:
            raise ValueError(
                f"cannot tell {', '.join(versions)} apart in a short label; "
                "name the files with LABEL=FILE"
            )
    return [f"{label}#{i + 1}" if counts[label] > 1 else label for i, label in enumerate(labels)]


def _mean(run, benchmark, pipeline, metric):
    result = run.results.get(benchmark, {}).get(pipeline)
    stats = result.metrics.get(metric) if result else None
    return stats.mean if stats else None


def _quartiles(values):
    if len(values) == 1:
        return values[0], values[0]
    q1, _, q3 = statistics.quantiles(values, n=4, method="inclusive")
    return q1, q3


def _pct(ratio):
    return round((ratio - 1) * 100, 2)


def _short_version(solc_version):
    # Date-stamped prereleases (ci./nightly./develop.) mark how solc was built, not which version it is.
    match = re.match(r"(\d+\.\d+\.\d+)(?:-((?!(?:ci|nightly|develop)\.\d)[^+]+))?", solc_version)
    if not match:
        return solc_version
    version, prerelease = match.groups()
    return f"{version}-{prerelease}" if prerelease else version


def _commit(solc_version):
    match = re.search(r"commit\.([0-9a-f]+)", solc_version)
    return match.group(1)[:8] if match else None
