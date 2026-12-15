"""CLI entry point for solc-bench."""

import os
import sys
from argparse import ArgumentParser, ArgumentTypeError, RawDescriptionHelpFormatter
from collections import Counter
from pathlib import Path

from solc_bench import VERSION
from solc_bench.add_benchmark.capture_contract import capture_contract
from solc_bench.benchmark import BenchmarkSuite
from solc_bench.compare import compare_pipelines, compare_compiler_versions
from solc_bench.config import (
    DEFAULT_PIPELINES,
    DEFAULT_RESULT_FILENAME,
    RUN_PIPELINES,
    load_benchmarks,
)
from solc_bench.extract import extract_inputs
from solc_bench.fetch import FetchError, fetch_solc
from solc_bench.host import check_variance_factors
from solc_bench.metrics import ALL_METRICS, DEFAULT_SHOWN_METRICS, HIDDEN
from solc_bench import reporter, trend
from solc_bench.results import ResultFile
from solc_bench.solidity import validate_standard_json

DEFAULT_ITERATIONS = 3
SUMMARY_MIN_BENCHMARKS = 10


def _split_tags(raw):
    """Parse a comma-separated --tags value into a normalized list."""
    if not raw:
        return None
    out = []
    seen = set()
    for item in raw.split(","):
        cleaned = item.strip().lower()
        if not cleaned or cleaned in seen:
            continue
        seen.add(cleaned)
        out.append(cleaned)
    return out or None


def solc_binary(value):
    """argparse type for --solc: existing executable, returned as absolute path."""
    path = Path(value).resolve()
    if not path.is_file():
        raise ArgumentTypeError(f"solc binary not found: {value}")
    if not os.access(path, os.X_OK):
        raise ArgumentTypeError(f"solc not executable: {path}")
    return str(path)


def evmone_binary(value):
    """argparse type for --evmone: existing executable, returned as a Path."""
    path = Path(value).resolve()
    if not path.is_file():
        raise ArgumentTypeError(f"evmone binary not found: {value}")
    if not os.access(path, os.X_OK):
        raise ArgumentTypeError(f"evmone not executable: {path}")
    return path


def cmd_capture_contract(args):
    rpc_url = args.rpc_url or os.environ.get("ETH_RPC_URL")
    if not rpc_url:
        raise ValueError(
            "--rpc-url or ETH_RPC_URL environment variable is required "
            "(must be a trace-capable endpoint, i.e. debug_traceTransaction "
            "with prestateTracer support - most free public nodes don't have this)"
        )
    etherscan_api_key = args.etherscan_api_key or os.environ.get("ETHERSCAN_API_KEY")
    if not etherscan_api_key:
        raise ValueError("--etherscan-api-key or ETHERSCAN_API_KEY environment variable is required")
    output_dir = Path(args.output_dir)
    paths = capture_contract(
        args.address, rpc_url, etherscan_api_key, args.evmone, output_dir,
        args.limit, args.max_selectors, args.min_calls, args.force,
        args.end_block, args.target_address,
    )
    for path in paths:
        print(f"Wrote fixture: {path}", file=sys.stderr)
    print(f"Wrote: {output_dir / 'targets.toml'}", file=sys.stderr)
    return 0


def cmd_run(args):
    if args.iterations < 1:
        raise ValueError("--iterations must be at least 1")

    if args.output_dir is not None:
        output_dir = args.output_dir
    elif args.output_file:
        output_dir = str(Path(args.output_file).parent)
    else:
        output_dir = "."

    result_path = (
        Path(args.output_file)
        if args.output_file
        else Path(output_dir) / DEFAULT_RESULT_FILENAME
    )
    if result_path.exists():
        flag = "--output-file" if args.output_file else "--output-dir"
        raise FileExistsError(
            f"results file already exists: {result_path} "
            f"(remove it or choose a different {flag})"
        )

    if args.input_file:
        if args.only:
            raise ValueError("--only cannot be used with an input file")
        if args.tags:
            raise ValueError("--tags cannot be used with an input file")
        if not Path(args.input_file).is_file():
            raise FileNotFoundError(f"input file not found: {args.input_file}")
        if not args.input_file.endswith((".sol", ".json")):
            raise ValueError(
                f"unsupported file type: {args.input_file} (expected .sol or .json)"
            )
        if args.input_file.endswith(".json"):
            validate_standard_json(args.input_file)
    elif not args.benchmark_dir:
        raise ValueError(
            "--benchmark-dir is required for suite runs. "
            "Populate one with `solc-bench extract`."
        )

    suite = BenchmarkSuite(
        args.solc,
        args.iterations,
        output_dir,
        keep_inputs=args.keep_inputs,
        output_file=args.output_file,
        evmone=args.evmone,
        yul_optimizations=args.yul_optimizations,
    )
    print(f"solc: {suite.solc_version}", file=sys.stderr)
    print(f"iterations: {args.iterations}", file=sys.stderr)
    if args.yul_optimizations is not None:
        print(f"Yul optimizations: {args.yul_optimizations}", file=sys.stderr)
    perf_str = (
        "available (using hardware counters)"
        if suite.use_perf
        else "not available (using rusage only)"
    )
    print(f"perf: {perf_str}", file=sys.stderr)

    for w in check_variance_factors():
        print(f"warning: {w}", file=sys.stderr)

    pipelines = _resolve_pipelines(args)
    if args.input_file:
        suite.run_file(args.input_file, pipelines, args.no_optimize)
    else:
        tags = _split_tags(args.tags)
        suite.run_suite(
            args.benchmark_dir,
            args.only,
            pipelines,
            args.no_optimize,
            tags,
        )

    suite.write_results(stdout=args.stdout)
    return 0


def _resolve_pipelines(args):
    """The pipelines `run` was asked for, or None for the per-benchmark default."""
    if args.pipelines:
        names = [p.strip() for p in args.pipelines.split(",") if p.strip()]
        unknown = [p for p in names if p not in RUN_PIPELINES]
        if unknown:
            raise ValueError(
                f"unknown pipeline(s) {', '.join(unknown)}; "
                f"choose from {', '.join(RUN_PIPELINES)}"
            )
        return names
    return [args.pipeline] if args.pipeline else None


def cmd_compare(args):
    baseline_file, baseline_selected = _split_pipeline_selector(args.baseline)
    target_file, target_selected = _split_pipeline_selector(args.target)
    # A pipeline named for one file only is read from both.
    baseline_selected = baseline_selected or target_selected
    target_selected = target_selected or baseline_selected
    two_pipelines = baseline_selected != target_selected
    if two_pipelines and args.per_function:
        raise ValueError("--per-function is not supported between two pipelines")
    shown_metrics = ALL_METRICS if args.show_hidden else DEFAULT_SHOWN_METRICS
    plot_metrics = _parse_plot_metrics(args.plot_metric, shown_metrics)

    baseline_data = _load_shown_results(baseline_file, args.show_hidden)
    target_data = _load_shown_results(target_file, args.show_hidden)
    if baseline_selected:
        baseline_data = _only_pipeline(baseline_file, baseline_data, baseline_selected)
        target_data = _only_pipeline(target_file, target_data, target_selected)

    if two_pipelines:
        result = compare_pipelines(
            baseline_data, baseline_selected, target_data, target_selected
        )
        if not result.benchmarks:
            raise ValueError(
                f"no benchmark has both {baseline_selected} results in {baseline_file} "
                f"and {target_selected} results in {target_file}"
            )
        table_fn = reporter.cross_pipeline_table
        plot_fn = lambda path: _plot_cross_pipeline(
            baseline_data, target_data, baseline_selected, target_selected, plot_metrics, path
        )
    else:
        result = compare_compiler_versions(baseline_data, target_data)
        if not result.benchmarks:
            raise ValueError(
                f"no benchmark has results for the same pipeline in both {baseline_file} "
                f"and {target_file}"
            )
        table_fn = reporter.cross_version_table
        plot_fn = lambda path: _plot_cross_version(
            baseline_data, target_data, plot_metrics, path
        )

    if args.output:
        reporter.write_comparison_json(result, args.output)

    table_fn(result)
    if args.per_function:
        reporter.cross_version_per_function_table(result, sort_by=args.per_function)
    if args.summary or len(result.benchmarks) >= SUMMARY_MIN_BENCHMARKS:
        reporter.summary(result)

    if args.plot:
        plot_fn(args.plot)
        print(f"Plot written to {args.plot}", file=sys.stderr)

    return 0


def _split_pipeline_selector(argument):
    """Split a FILE:PIPELINE argument into (file, pipeline); plain FILE gives (file, None)."""
    file, colon, pipeline = argument.rpartition(":")
    # An existing file is taken as is, even if its own name contains a colon.
    if not colon or Path(argument).exists():
        return argument, None
    if not file or not pipeline:
        raise ValueError(f"expected FILE:PIPELINE, got '{argument}'")
    return file, pipeline


def _only_pipeline(file, data, pipeline):
    """`data` reduced to the results of one pipeline, which it must hold."""
    results = {
        name: {pipeline: pipelines[pipeline]}
        for name, pipelines in data.results.items()
        if pipeline in pipelines
    }
    if not results:
        held = ", ".join(_held_pipelines(data)) or "no results"
        raise ValueError(f"{file} has no {pipeline} results (it holds: {held})")
    return data.model_copy(update={"results": results})


def _held_pipelines(data):
    return sorted({pipeline for pipelines in data.results.values() for pipeline in pipelines})


def _plot_cross_version(baseline, target, metrics, path):
    from solc_bench.plot import plot_cross_version
    plot_cross_version(baseline, target, metrics, path)


def _plot_cross_pipeline(ref_results, target_results, ref, target, metrics, path):
    from solc_bench.plot import plot_cross_pipeline
    plot_cross_pipeline(ref_results, target_results, ref, target, metrics, path)


def _load_shown_results(path, show_hidden):
    data = ResultFile.load(path)
    if not show_hidden:
        for pipelines in data.results.values():
            for result in pipelines.values():
                for name in HIDDEN:
                    result.metrics.pop(name, None)
    return data


def _parse_plot_metrics(raw, shown_metrics):
    metrics = [m.strip() for m in raw.split(",") if m.strip()]
    if not metrics:
        raise ValueError("--plot-metric must list at least one metric")
    unknown = [m for m in metrics if m not in shown_metrics]
    if unknown:
        raise ValueError(f"unknown metric in --plot-metric: {', '.join(unknown)}")
    return metrics


def cmd_trend(args):
    if len(args.results) < 2:
        raise ValueError("trend needs at least two result files")
    parsed = []
    for argument in args.results:
        label, rest = _split_label(argument)
        parsed.append((label, *_split_pipeline_selector(rest)))
    named = {pipeline for _, _, pipeline in parsed if pipeline}
    if len(named) > 1:
        raise ValueError(
            f"trend follows one pipeline across files, got {', '.join(sorted(named))}"
        )
    pipeline = next(iter(named), None)

    runs = []
    for _, file, _ in parsed:
        data = _load_shown_results(file, args.show_hidden)
        runs.append(_only_pipeline(file, data, pipeline) if pipeline else data)
    defaults = iter(trend.run_labels([run for (label, _, _), run in zip(parsed, runs) if not label]))
    labels = [label or next(defaults) for label, _, _ in parsed]
    repeated = sorted(label for label, count in Counter(labels).items() if count > 1)
    if repeated:
        raise ValueError(f"column labels must differ, got more than once: {', '.join(repeated)}")

    for label, missing in zip(labels, trend.missing_benchmarks(runs)):
        if missing:
            names = ", ".join(f"{b} ({p})" for b, p in missing)
            print(
                f"warning: {label} lacks {len(missing)} result(s) other files have, "
                f"left out of every column: {names}",
                file=sys.stderr,
            )
    for label, missing in zip(labels, trend.missing_metrics(runs)):
        if missing:
            names = ", ".join(f"{m} ({p}, {n} benchmark(s))" for (m, p), n in missing.items())
            print(
                f"warning: {label} lacks metrics other files have, "
                f"left out of those metrics' rows: {names}",
                file=sys.stderr,
            )

    series = trend.compute_trend(runs)
    if not series:
        raise ValueError("no benchmark has results in every file")
    reporter.trend_table(labels, runs, series)

    if args.plot_dir:
        from solc_bench.plot import plot_trend
        plot_trend(labels, series, args.plot_dir)
        print(f"Plots written to {args.plot_dir}", file=sys.stderr)
    return 0


def _split_label(argument):
    """Split a LABEL=FILE argument into (label, file); plain FILE gives (None, file)."""
    label, equals, file = argument.partition("=")
    # As for FILE:PIPELINE, an existing file is taken as is, with or without a selector.
    without_selector = argument.rpartition(":")[0]
    if not equals or Path(argument).exists() or (without_selector and Path(without_selector).exists()):
        return None, argument
    if not label or not file:
        raise ValueError(f"expected LABEL=FILE, got '{argument}'")
    return label, file


def cmd_extract(args):
    output_dir = args.output_dir or Path(args.project).parent
    project_name = Path(args.project).resolve().name
    exclude = _benchmark_exclude(output_dir, project_name)

    print(f"Extracting inputs from {args.project}...", file=sys.stderr)
    if not extract_inputs(args.solc, args.project, output_dir, exclude=exclude):
        return 1
    print("Done.", file=sys.stderr)
    return 0


def _benchmark_exclude(benchmark_dir, name):
    """Return the ``exclude`` source-path list for a benchmark, or [].

    Looks up the entry matching the project directory name in
    benchmarks.toml; returns [] if there is no benchmarks.toml, no matching
    entry, or no ``exclude`` key.
    """
    try:
        benchmarks = load_benchmarks(benchmark_dir)
    except FileNotFoundError:
        return []
    raw = benchmarks.get(name, {}).get("exclude", [])
    if not isinstance(raw, (list, tuple)):
        print(
            f"warning: '{name}' has 'exclude' of unsupported type "
            f"{type(raw).__name__}, ignoring",
            file=sys.stderr,
        )
        return []
    return [str(x) for x in raw]


def cmd_fetch(args):
    output = Path(args.output) if args.output else Path.cwd() / f"solc-{args.ref.replace(':', '-')}"
    source = fetch_solc(args.ref, output, args.force)
    print(f"Source:  {source}", file=sys.stderr)
    print(f"Wrote:   {output.resolve()}", file=sys.stderr)
    return 0


def cmd_list(args):
    if args.metrics:
        width = max(map(len, DEFAULT_SHOWN_METRICS))
        for name, (description, unit) in sorted(DEFAULT_SHOWN_METRICS.items()):
            print(f"  {name:<{width}} [{unit}] {description}")
        return 0

    if not args.benchmark_dir:
        raise ValueError(
            "--benchmark-dir is required (or pass --metrics to list metrics). "
            "Populate a suite with `solc-bench extract`."
        )
    benchmarks = load_benchmarks(args.benchmark_dir)

    if args.tags:
        counts = Counter(
            tag for cfg in benchmarks.values() for tag in cfg.get("tags", [])
        )
        if not counts:
            print("(no tags defined)", file=sys.stderr)
            return 0
        for tag, count in sorted(counts.items()):
            print(f"  {tag:<20} {count} benchmark(s)")
        return 0

    has_tags = any(cfg.get("tags") for cfg in benchmarks.values())
    for name, config in benchmarks.items():
        source = config.get("source", "")
        version = config.get("version", "")
        pipelines = ", ".join(config.get("pipelines", []))
        line = f"  {name:<30} {version:<12} {pipelines:<20}"
        if has_tags:
            tags = ", ".join(config.get("tags", []))
            line += f" {tags:<24}"
        line += f" {source}"
        print(line)
    return 0


def build_parser():
    parser = ArgumentParser(
        prog="solc-bench",
        description="Solidity compiler benchmark tool",
        allow_abbrev=False,
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {VERSION}")
    subparsers = parser.add_subparsers(required=True)

    run_parser = subparsers.add_parser("run", help="Run benchmarks", allow_abbrev=False)
    run_parser.set_defaults(func=cmd_run)
    run_parser.add_argument("--solc", required=True, type=solc_binary, help="Path to solc binary")
    run_parser.add_argument(
        "--only", default=None, help="Comma-separated benchmark names"
    )
    run_parser.add_argument(
        "--tags",
        default=None,
        help=(
            "Comma-separated tags; selects benchmarks carrying any listed "
            "tag. Combined with --only via AND."
        ),
    )
    run_parser.add_argument(
        "--iterations",
        type=int,
        default=DEFAULT_ITERATIONS,
        help=f"Number of iterations (default: {DEFAULT_ITERATIONS})",
    )
    run_parser.add_argument(
        "--output-dir",
        default=None,
        help="Output directory for results and logs (default: current directory)",
    )
    run_parser.add_argument(
        "-o",
        "--output-file",
        default=None,
        help=(
            "Write result JSON to this file instead of "
            f"<output-dir>/{DEFAULT_RESULT_FILENAME}"
        ),
    )
    run_parser.add_argument(
        "--stdout",
        action="store_true",
        default=False,
        help="Also print results to stdout",
    )
    run_parser.add_argument(
        "--benchmark-dir",
        default=None,
        help=(
            "Directory containing benchmarks.toml and the input JSONs it "
            "references. Required for suite runs, ignored when an "
            "input_file is given. Populate with `solc-bench extract`."
        ),
    )
    pipeline_group = run_parser.add_mutually_exclusive_group()
    pipeline_group.add_argument(
        "--pipeline",
        choices=RUN_PIPELINES,
        default=None,
        help="Single compilation pipeline (default: per-benchmark defaults)",
    )
    pipeline_group.add_argument(
        "--pipelines",
        default=None,
        metavar="A,B",
        help=(
            "Comma-separated pipelines to run for every benchmark, e.g. "
            f"'{','.join(DEFAULT_PIPELINES)}'. Overrides the per-benchmark "
            "`pipelines` in benchmarks.toml"
        ),
    )
    run_parser.add_argument(
        "--no-optimize",
        action="store_true",
        default=False,
        help="Disable optimizer (default: optimizer enabled)",
    )
    run_parser.add_argument(
        "--yul-optimizations",
        default=None,
        metavar="STEPS",
        help=(
            "Yul optimizer step sequence for every pipeline, as for solc's "
            "--yul-optimizations: 'STEPS' or 'STEPS:CLEANUP_STEPS' "
            "(default: solc's default sequence). Skips forge gas"
        ),
    )
    run_parser.add_argument(
        "--keep-inputs",
        action="store_true",
        default=False,
        help=(
            "Save each post-override standard-json input under "
            "<output-dir>/inputs/<name>.<pipeline>.json"
        ),
    )
    run_parser.add_argument(
        "--evmone",
        default=None,
        type=evmone_binary,
        help=(
            "Path to the evmone binary. When given, also replays "
            "each benchmark's <benchmark-dir>/gas/<name>/ fixtures using the "
            "bytecode just compiled - default: skip gas-fixture benchmarking"
        ),
    )
    run_parser.add_argument(
        "input_file",
        nargs="?",
        default=None,
        help="Solidity source file (.sol) or standard-json input (.json)",
    )

    cmp_parser = subparsers.add_parser(
        "compare",
        help="Compare two result files",
        description=(
            "Compare two result files, the baseline first. "
            "FILE:PIPELINE reads only that pipeline:\n"
            "  solc-bench compare baseline/bench-results.json "
            "target/bench-results.json\n"
            "  solc-bench compare bench-results.json:evmasm "
            "bench-results.json:ir"
        ),
        formatter_class=RawDescriptionHelpFormatter,
        allow_abbrev=False,
    )
    cmp_parser.set_defaults(func=cmd_compare)
    cmp_parser.add_argument(
        "baseline",
        metavar="bench-results.json",
        help="Baseline result JSON, or FILE:PIPELINE",
    )
    cmp_parser.add_argument(
        "target",
        metavar="target_bench-results.json",
        help="Target result JSON, or FILE:PIPELINE",
    )
    cmp_parser.add_argument(
        "--output", default=None, help="Write comparison JSON to file"
    )
    cmp_parser.add_argument(
        "--per-function",
        nargs="?",
        const="median",
        default=None,
        choices=["min", "mean", "median", "max"],
        help=(
            "Print per-function gas deltas, sort by |delta of STAT| "
            "(default: median). Not supported between two pipelines."
        ),
    )
    cmp_parser.add_argument(
        "--show-hidden",
        action="store_true",
        help=(
            "Also report metrics hidden by default "
            f"({', '.join(sorted(HIDDEN))}), and accept them in "
            "--plot-metric."
        ),
    )
    cmp_parser.add_argument(
        "--plot",
        default=None,
        metavar="PATH",
        help=(
            "Write a boxplot of the per-iteration samples to PATH "
            "(e.g. plot.png). Requires the 'plot' extra: "
            "pip install 'solc-bench[plot]'."
        ),
    )
    cmp_parser.add_argument(
        "--summary",
        action="store_true",
        help=(
            "Always print the summary (by default only with at least "
            f"{SUMMARY_MIN_BENCHMARKS} benchmarks)"
        ),
    )
    cmp_parser.add_argument(
        "--plot-metric",
        default="cpu_time",
        help=(
            "Metric(s) to plot, comma-separated for multiple panels "
            "(default: cpu_time). E.g. wall_time,peak_rss"
        ),
    )

    trend_parser = subparsers.add_parser(
        "trend",
        help="Follow each metric across several result files",
        description=(
            "Geomean change of each metric across result files, relative to the first,\n"
            "e.g. one file per solc release. Labels default to the solc version;\n"
            "LABEL=FILE names a column, FILE:PIPELINE reads only that pipeline\n"
            "from every file:\n"
            "  solc-bench trend 0.8.35.json 0.8.36.json develop=develop.json\n"
            "  solc-bench trend a.json:evmasm b.json c.json --plot-dir plots/"
        ),
        formatter_class=RawDescriptionHelpFormatter,
        allow_abbrev=False,
    )
    trend_parser.set_defaults(func=cmd_trend)
    trend_parser.add_argument(
        "results",
        nargs="+",
        metavar="[LABEL=]FILE[:PIPELINE]",
        help="Result JSONs, oldest first; the first is the baseline",
    )
    trend_parser.add_argument(
        "--plot-dir",
        default=None,
        metavar="DIR",
        help=(
            "Write one <metric>.png per metric to DIR. Requires the 'plot' "
            "extra: pip install 'solc-bench[plot]'."
        ),
    )
    trend_parser.add_argument(
        "--show-hidden",
        action="store_true",
        help=f"Also report metrics hidden by default ({', '.join(sorted(HIDDEN))})",
    )

    ext_parser = subparsers.add_parser(
        "extract", help="Extract standard-json inputs from a Forge project",
        allow_abbrev=False,
    )
    ext_parser.set_defaults(func=cmd_extract)
    ext_parser.add_argument("--solc", required=True, type=solc_binary, help="Path to solc binary")
    ext_parser.add_argument(
        "--project", required=True, help="Path to Forge project directory"
    )
    ext_parser.add_argument(
        "--output-dir",
        default=None,
        help="Output directory for generated files (default: project parent)",
    )

    fetch_parser = subparsers.add_parser(
        "fetch",
        help="Download a solc binary from a release tag or branch",
        description=(
            "Download a Linux x86_64 solc binary for the given ref.\n"
            "  Release tag (e.g. v0.8.35): fetched from the argotorg/solidity GitHub release.\n"
            "  Branch (e.g. develop): fetched from the latest successful CircleCI b_ubu_static job.\n"
            "  Fork branch (e.g. owner:branch): looked up on the fork's owner/solidity repo."
        ),
        formatter_class=RawDescriptionHelpFormatter,
        allow_abbrev=False,
    )
    fetch_parser.set_defaults(func=cmd_fetch)
    fetch_parser.add_argument(
        "ref",
        help="Release tag (e.g. v0.8.35), branch (e.g. develop), or fork branch (e.g. owner:branch)",
    )
    fetch_parser.add_argument(
        "--output",
        default=None,
        help="Destination path (default: ./solc-{ref})",
    )
    fetch_parser.add_argument(
        "--force",
        action="store_true",
        default=False,
        help="Overwrite the destination if it already exists",
    )

    capture_contract_parser = subparsers.add_parser(
        "capture-contract",
        help=(
            "Discover a contract's most popular calls and capture a "
            "gas-bench fixture for each (run via `solc-bench run --evmone`)"
        ),
        allow_abbrev=False,
    )
    capture_contract_parser.set_defaults(func=cmd_capture_contract)
    capture_contract_parser.add_argument("address", help="Mainnet contract address to scan")
    capture_contract_parser.add_argument(
        "--output-dir", required=True, help="Directory to write fixtures + targets.toml to"
    )
    capture_contract_parser.add_argument(
        "--evmone",
        required=True,
        type=evmone_binary,
        help="Path to the evmone binary",
    )
    capture_contract_parser.add_argument(
        "--rpc-url",
        default=None,
        help="Trace-capable JSON-RPC endpoint (default: $ETH_RPC_URL)",
    )
    capture_contract_parser.add_argument(
        "--etherscan-api-key",
        default=None,
        help="Etherscan API key, for discovery (default: $ETHERSCAN_API_KEY)",
    )
    capture_contract_parser.add_argument(
        "--limit", type=int, default=500, help="Recent transactions to scan for popular calls"
    )
    capture_contract_parser.add_argument(
        "--max-selectors", type=int, default=5, help="Max distinct selectors to capture"
    )
    capture_contract_parser.add_argument(
        "--min-calls", type=int, default=1, help="Minimum call count for a selector to qualify"
    )
    capture_contract_parser.add_argument(
        "--force",
        action="store_true",
        default=False,
        help="Overwrite existing fixtures/targets.toml",
    )
    capture_contract_parser.add_argument(
        "--end-block",
        type=int,
        default=None,
        help="Only scan calls up to this block (e.g. a proxy since upgraded past the implementation being benchmarked)",
    )
    capture_contract_parser.add_argument(
        "--target-address",
        default=None,
        help="Bytecode-swap target for the stub targets.toml, if different from `address` (e.g. address is a proxy)",
    )

    list_parser = subparsers.add_parser(
        "list", help="List configured benchmarks or available metrics",
        allow_abbrev=False,
    )
    list_parser.set_defaults(func=cmd_list)
    list_parser.add_argument(
        "--metrics", action="store_true", help="List available metrics instead"
    )
    list_parser.add_argument(
        "--tags",
        action="store_true",
        help="List all tags defined across benchmarks instead",
    )
    list_parser.add_argument(
        "--benchmark-dir",
        default=None,
        help="Suite directory containing benchmarks.toml (required unless --metrics)",
    )

    return parser


def main():
    parser = build_parser()
    args = parser.parse_args()

    try:
        return args.func(args)
    except (FileNotFoundError, FileExistsError, PermissionError, ValueError, FetchError) as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1
