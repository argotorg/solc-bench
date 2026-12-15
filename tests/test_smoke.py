import json
import os
import shlex
import subprocess
import tomllib
from pathlib import Path

import pytest

from solc_bench.metrics import HIDDEN

REPO = Path(__file__).resolve().parent.parent
BENCHMARK_DIR = REPO / "benchmark_data"

SUITE_BENCHMARKS = {
    "weth9": ["evmasm", "ir"],
    "solidity-chains": ["evmasm"],
}

CONTRACT = """\
// SPDX-License-Identifier: GPL-3.0
pragma solidity >=0.8.0;

contract Counter {
    uint256 public count;

    function increment() external {
        count += 1;
    }
}
"""


@pytest.fixture(scope="session")
def solc():
    solc_location = os.environ.get("SOLC")
    if not solc_location:
        pytest.skip("set SOLC to a solc binary to run the smoke tests")
    path = Path(solc_location).resolve()
    if not path.is_file():
        pytest.fail(f"SOLC does not point to a file: {path}")
    return str(path)


@pytest.fixture(scope="session")
def cli():
    command = shlex.split(os.environ.get("SOLC_BENCH", "solc-bench"))

    def run(*args, check=True):
        argv = [*command, *(str(a) for a in args)]
        proc = subprocess.run(argv, capture_output=True, text=True)
        if check and proc.returncode != 0:
            pytest.fail(
                f"{shlex.join(argv)} exited with {proc.returncode}\n"
                f"--- stdout ---\n{proc.stdout}\n--- stderr ---\n{proc.stderr}"
            )
        return proc

    return run


@pytest.fixture(scope="session")
def contract(tmp_path_factory):
    path = tmp_path_factory.mktemp("src") / "Counter.sol"
    path.write_text(CONTRACT, encoding="utf-8")
    return path


def load_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def assert_metric(result, metric, positive=True):
    stats = result[metric]
    assert stats["values"], f"{metric} has no samples"
    assert "median" in stats and "mean" in stats
    if positive:
        assert stats["median"] > 0, f"{metric} median is not positive"


def assert_result_file(path, solc_version=None):
    data = load_json(path)
    for key in ("solc_bench_version", "solc_version", "timestamp", "iterations",
                "hardware", "environment", "results"):
        assert key in data, f"missing top-level key {key}"
    if solc_version is not None:
        assert data["solc_version"] == solc_version
    return data


def test_version(cli):
    assert cli("--version").stdout.startswith("solc-bench ")


def test_list_benchmarks_includes_subsets(cli):
    out = cli("list", "--benchmark-dir", BENCHMARK_DIR).stdout
    for name in SUITE_BENCHMARKS:
        assert name in out
    # `include = ["subsets"]` pulls in subsets/benchmarks.toml under a prefix.
    assert "subsets/openzeppelin-timelock-5.6.1" in out


def test_list_tags(cli):
    out = cli("list", "--tags", "--benchmark-dir", BENCHMARK_DIR).stdout
    assert "fast" in out
    assert "benchmark(s)" in out


def test_list_metrics(cli):
    out = cli("list", "--metrics").stdout
    listed = [line.split()[0] for line in out.splitlines()]
    for metric in ("cpu_time", "wall_time", "peak_rss", "creation_size",
                   "runtime_size", "deployment_gas", "cache_miss_rate"):
        assert metric in listed
    for metric in HIDDEN:
        assert metric not in listed


def test_list_without_benchmark_dir_fails(cli):
    proc = cli("list", check=False)
    assert proc.returncode == 1
    assert "--benchmark-dir is required" in proc.stderr


def test_run_single_sol_file(cli, solc, contract, tmp_path):
    out = tmp_path / "single.json"
    proc = cli(
        "run", "--solc", solc, "--iterations", "2",
        "--pipelines", "evmasm,ir", "-o", out, contract,
    )
    assert "solc:" in proc.stderr
    assert "Results written to" in proc.stderr

    data = assert_result_file(out)
    assert data["iterations"] == 2
    assert list(data["results"]) == ["Counter"]
    pipelines = data["results"]["Counter"]
    assert set(pipelines) == {"evmasm", "ir"}
    for result in pipelines.values():
        for metric in ("cpu_time", "wall_time", "peak_rss",
                       "creation_size", "runtime_size"):
            assert_metric(result, metric)
        assert len(result["cpu_time"]["values"]) == 2
        assert "stddev" in result["cpu_time"]
        assert result.get("errors", 0) == 0


def test_run_single_json_file_with_stdout(cli, solc, contract, tmp_path):
    standard_json = tmp_path / "Counter.json"
    standard_json.write_text(json.dumps({
        "language": "Solidity",
        "sources": {"Counter.sol": {"content": CONTRACT}},
        "settings": {"outputSelection": {"*": {"*": ["evm.bytecode.object"]}}},
    }), encoding="utf-8")
    out = tmp_path / "json.json"
    proc = cli(
        "run", "--solc", solc, "--iterations", "1", "--pipeline", "evmasm",
        "--stdout", "-o", out, standard_json,
    )
    printed = json.loads(proc.stdout)
    assert printed == load_json(out)
    assert set(printed["results"]["Counter"]) == {"evmasm"}


def test_run_suite_by_name(cli, solc, tmp_path):
    out_dir = tmp_path / "suite"
    cli(
        "run", "--solc", solc, "--iterations", "1",
        "--benchmark-dir", BENCHMARK_DIR,
        "--only", ",".join(SUITE_BENCHMARKS), "--output-dir", out_dir,
    )
    data = assert_result_file(out_dir / "bench-results.json")
    assert set(data["results"]) == set(SUITE_BENCHMARKS)
    for name, expected_pipelines in SUITE_BENCHMARKS.items():
        assert set(data["results"][name]) == set(expected_pipelines), name
        for result in data["results"][name].values():
            assert_metric(result, "cpu_time")
            assert_metric(result, "creation_size")


COUNTER_TEST = """\
// SPDX-License-Identifier: GPL-3.0
pragma solidity >=0.8.0;

import "../src/Counter.sol";

contract CounterTest {
    function testIncrement() external {
        Counter counter = new Counter();
        counter.increment();
        require(counter.count() == 1);
    }
}
"""


def test_run_suite_reports_sizes_with_and_without_tests(cli, solc, contract, tmp_path):
    suite = tmp_path / "suite"
    suite.mkdir()
    (suite / "benchmarks.toml").write_text(
        '[project]\npipelines = ["evmasm"]\nnon_test_paths = ["src/"]\n'
        '[stale-paths]\npipelines = ["evmasm"]\nnon_test_paths = ["src/", "contracts/"]\n',
        encoding="utf-8",
    )
    standard_json = json.dumps({
        "language": "Solidity",
        "sources": {
            "src/Counter.sol": {"content": CONTRACT},
            "test/Counter.t.sol": {"content": COUNTER_TEST},
        },
        "settings": {"outputSelection": {"*": {"*": ["evm.bytecode.object"]}}},
    })
    for name in ("project", "stale-paths"):
        (suite / f"{name}.json").write_text(standard_json, encoding="utf-8")
    out = tmp_path / "out.json"
    proc = cli("run", "--solc", solc, "--iterations", "1", "--benchmark-dir", suite, "-o", out)

    # Ground truth for the size without tests: Counter compiled on its own.
    alone = tmp_path / "alone.json"
    cli("run", "--solc", solc, "--iterations", "1", "--pipeline", "evmasm", "-o", alone, contract)
    counter_size = load_json(alone)["results"]["Counter"]["evmasm"]["creation_size"]["median"]

    results = load_json(out)["results"]
    result = results["project"]["evmasm"]
    assert result["creation_size_no_tests"]["median"] == counter_size
    # CounterTest embeds Counter's creation code to deploy it.
    assert result["creation_size"]["median"] > 2 * counter_size
    assert "creation_size_no_tests" not in load_json(alone)["results"]["Counter"]["evmasm"]

    # An entry no source is under would silently count something else.
    assert "stale-paths" not in results
    assert "stale-paths: skipping: non_test_paths ['contracts/'] match no source" in proc.stderr


def test_run_suite_reports_gas_used_with_evmone(cli, solc, evmone, tmp_path):
    out = tmp_path / "gas.json"
    cli(
        "run", "--solc", solc, "--iterations", "1",
        "--benchmark-dir", BENCHMARK_DIR,
        "--only", "weth9", "--evmone", evmone, "-o", out,
    )
    data = load_json(out)
    result = data["results"]["weth9"]
    assert set(result) == {"evmasm", "ir"}

    gas_dir = BENCHMARK_DIR / "gas" / "weth9"
    (target,) = tomllib.loads((gas_dir / "targets.toml").read_text())["target"]
    prefix = f"{target['contract_name']}@{target['address'][2:10]}"
    expected_functions = {f"{prefix}.{p.stem}" for p in gas_dir.glob("*.json")}

    for pipeline in result.values():
        assert_metric(pipeline, "gas_used")
        assert all(v == pipeline["gas_used"]["median"] for v in pipeline["gas_used"]["values"])
        functions = pipeline["functions"]
        assert set(functions) == expected_functions
        for name in functions:
            assert_metric(functions, name)
            assert all(v == functions[name]["median"] for v in functions[name]["values"])

        assert pipeline["gas_used"]["median"] == sum(m["median"] for m in functions.values())


def test_run_suite_pipeline_override_and_tags(cli, solc, tmp_path):
    out = tmp_path / "tags.json"
    cli(
        "run", "--solc", solc, "--iterations", "1",
        "--benchmark-dir", BENCHMARK_DIR,
        "--only", "solidity-chains", "--tags", "fast",
        "--pipeline", "ir", "-o", out,
    )
    data = load_json(out)
    # --pipeline overrides the entry's `pipelines = ["evmasm"]`.
    assert set(data["results"]["solidity-chains"]) == {"ir"}


def test_run_ethdebug_pipeline(cli, solc, contract, tmp_path):
    out = tmp_path / "ethdebug.json"
    cli(
        "run", "--solc", solc, "--iterations", "1", "--no-optimize",
        "--pipelines", "ir,ir-ethdebug", "-o", out, contract,
    )
    results = load_json(out)["results"]["Counter"]
    assert set(results) == {"ir", "ir-ethdebug"}
    assert "ethdebug_size" not in results["ir"]
    assert_metric(results["ir-ethdebug"], "ethdebug_size")


def test_run_ethdebug_requires_no_optimize(cli, solc, contract, tmp_path):
    proc = cli(
        "run", "--solc", solc, "--pipeline", "ir-ethdebug",
        "-o", tmp_path / "x.json", contract, check=False,
    )
    assert proc.returncode == 1
    assert "Error:" in proc.stderr
    assert "--no-optimize" in proc.stderr


def test_run_yul_optimizations(cli, solc, contract, tmp_path):
    steps = "dhfoDgvulfnTUtnIf [xa[r]EscLMVcul] jmul:fDnTOcmu"
    out = tmp_path / "sequence.json"
    cli(
        "run", "--solc", solc, "--iterations", "1", "--pipeline", "ir",
        "--yul-optimizations", steps, "--keep-inputs",
        "--output-dir", tmp_path, "-o", out, contract,
    )
    data = load_json(out)
    assert data["yul_optimizations"] == steps
    assert_metric(data["results"]["Counter"]["ir"], "creation_size")
    optimizer = load_json(tmp_path / "inputs" / "Counter.ir.json")["settings"]["optimizer"]
    assert optimizer["enabled"] is True
    assert optimizer["details"]["yulDetails"]["optimizerSteps"] == steps


def test_run_without_yul_optimizations_records_none(cli, solc, contract, tmp_path):
    out = tmp_path / "default.json"
    cli("run", "--solc", solc, "--iterations", "1", "--pipeline", "ir", "-o", out, contract)
    assert "yul_optimizations" not in load_json(out)


def test_run_yul_optimizations_rejects_no_optimize(cli, solc, contract, tmp_path):
    proc = cli(
        "run", "--solc", solc, "--pipeline", "ir", "--no-optimize",
        "--yul-optimizations", "dhfoDgvulfnTUtnIf", "-o", tmp_path / "x.json", contract,
        check=False,
    )
    assert proc.returncode == 1
    assert "--yul-optimizations cannot be combined with --no-optimize" in proc.stderr


def test_run_refuses_to_overwrite_results(cli, solc, contract, tmp_path):
    out = tmp_path / "existing.json"
    out.write_text("{}", encoding="utf-8")
    proc = cli(
        "run", "--solc", solc, "--pipeline", "evmasm", "-o", out, contract,
        check=False,
    )
    assert proc.returncode == 1
    assert "results file already exists" in proc.stderr
    assert out.read_text(encoding="utf-8") == "{}"


def test_run_missing_solc_is_usage_error(cli, contract, tmp_path):
    proc = cli(
        "run", "--solc", tmp_path / "no-such-solc", contract, check=False,
    )
    assert proc.returncode == 2
    assert "solc binary not found" in proc.stderr


def test_run_reports_compile_errors(cli, solc, tmp_path):
    broken = tmp_path / "Broken.sol"
    broken.write_text(
        "// SPDX-License-Identifier: GPL-3.0\npragma solidity >=0.8.0;\n"
        "contract Broken { function f() external { undefined_symbol; } }\n",
        encoding="utf-8",
    )
    out_dir = tmp_path / "out"
    proc = cli(
        "run", "--solc", solc, "--pipeline", "evmasm",
        "--output-dir", out_dir, broken,
    )
    assert "No results to write" in proc.stderr
    log = out_dir / "Broken-evmasm.errors.log"
    assert log.is_file()
    assert "undefined_symbol" in log.read_text(encoding="utf-8")
    assert not (out_dir / "bench-results.json").exists()


# Answers --version like solc, compiles successfully CRASH_AFTER times, then crashes.
FAKE_SOLC = """\
#!/bin/sh
if [ "$1" = "--version" ]; then
    echo "Version: 0.8.99-fake"
    exit 0
fi
runs=$(cat "$0.runs" 2>/dev/null || echo 0)
echo $((runs + 1)) > "$0.runs"
if [ "$runs" -lt CRASH_AFTER ]; then
    echo '{}'
    exit 0
fi
echo "simulated internal compiler error" >&2
kill -KILL $$
"""


@pytest.mark.parametrize("crash_after", [0, 1], ids=["first-run", "second-run"])
def test_run_reports_solc_crash(cli, contract, tmp_path, crash_after):
    fake_solc = tmp_path / "solc"
    fake_solc.write_text(FAKE_SOLC.replace("CRASH_AFTER", str(crash_after)))
    fake_solc.chmod(0o755)
    out_dir = tmp_path / "out"
    proc = cli(
        "run", "--solc", fake_solc, "--iterations", "2", "--pipeline", "evmasm",
        "--output-dir", out_dir, contract,
    )
    log = out_dir / "Counter-evmasm.solc.log"
    assert "FAILED (solc " in proc.stderr
    assert str(log) in proc.stderr
    assert "simulated internal compiler error" in log.read_text(encoding="utf-8")
    assert not (out_dir / "bench-results.json").exists()


@pytest.fixture(scope="session")
def two_runs(cli, solc, contract, tmp_path_factory):
    out_dir = tmp_path_factory.mktemp("compare")
    paths = []
    for label in ("baseline", "target"):
        path = out_dir / f"{label}.json"
        cli(
            "run", "--solc", solc, "--iterations", "2",
            "--pipelines", "evmasm,ir", "-o", path, contract,
        )
        paths.append(path)
    return tuple(paths)


def test_compare_cross_version(cli, two_runs, tmp_path):
    baseline, target = two_runs
    cmp_json = tmp_path / "cmp.json"
    proc = cli("compare", baseline, target, "--summary", "--output", cmp_json)
    assert "Baseline:" in proc.stdout
    assert "Target:" in proc.stdout
    assert "Counter" in proc.stdout

    result = load_json(cmp_json)
    assert result["mode"] == "cross-version"
    run_info = {
        "solc_version", "timestamp", "iterations", "yul_optimizations", "hardware", "environment",
    }
    assert set(result["baseline"]) == set(result["target"]) == run_info
    assert set(result["benchmarks"]["Counter"]) == {"evmasm", "ir"}
    comparison = result["benchmarks"]["Counter"]["evmasm"]
    assert "cpu_time" in comparison and "creation_size" in comparison


def test_compare_two_pipelines_of_two_files(cli, two_runs, tmp_path):
    baseline, target = two_runs
    cmp_json = tmp_path / "cmp.json"
    cli("compare", f"{baseline}:evmasm", f"{target}:ir", "--output", cmp_json)
    baseline_run = load_json(baseline)
    target_run = load_json(target)
    result = load_json(cmp_json)
    assert result["mode"] == "cross-pipeline"
    assert result["ref"]["timestamp"] == baseline_run["timestamp"]
    assert result["target"]["timestamp"] == target_run["timestamp"]
    size = result["benchmarks"]["Counter"]["creation_size"]
    assert size["ref_mean"] == baseline_run["results"]["Counter"]["evmasm"]["creation_size"]["mean"]
    assert size["target_mean"] == target_run["results"]["Counter"]["ir"]["creation_size"]["mean"]


def test_compare_one_pipeline_of_two_files(cli, two_runs, tmp_path):
    baseline, target = two_runs
    cmp_json = tmp_path / "cmp.json"
    cli("compare", f"{baseline}:ir", f"{target}:ir", "--per-function", "--output", cmp_json)
    result = load_json(cmp_json)
    assert result["mode"] == "cross-version"
    assert set(result["benchmarks"]["Counter"]) == {"ir"}


@pytest.fixture
def results_with_hidden(tmp_path):
    metrics = {
        "cpu_time": {"values": [1, 1], "median": 1, "mean": 1},
        "cycles": {"values": [1, 1], "median": 1, "mean": 1},
    }
    path = tmp_path / "hidden.json"
    path.write_text(json.dumps({"results": {"C": {"evmasm": metrics, "ir": metrics}}}))
    return path


@pytest.mark.parametrize("mode", ["cross-version", "cross-pipeline"])
def test_compare_hides_metrics_unless_show_hidden(cli, results_with_hidden, tmp_path, mode):
    baseline = target = results_with_hidden
    if mode == "cross-version":
        args = [baseline, target]
    else:
        args = [f"{baseline}:evmasm", f"{baseline}:ir"]

    for show_hidden in (False, True):
        cmp_json = tmp_path / f"cmp-{show_hidden}.json"
        flags = ["--show-hidden"] if show_hidden else []
        proc = cli("compare", *args, *flags, "--output", cmp_json)
        comparison = load_json(cmp_json)["benchmarks"]["C"]
        if mode == "cross-version":
            comparison = comparison["evmasm"]

        assert "cpu_time" in comparison
        assert ("cycles" in comparison) == show_hidden
        assert ("cycles" in proc.stdout) == show_hidden


def test_compare_plot_metric_rejects_hidden_unless_show_hidden(cli, results_with_hidden):
    baseline = target = results_with_hidden
    proc = cli("compare", baseline, target, "--plot-metric", "cycles", check=False)
    assert proc.returncode == 1
    assert "unknown metric in --plot-metric: cycles" in proc.stderr
    cli("compare", baseline, target, "--plot-metric", "cycles", "--show-hidden")


def test_fetch_refuses_to_overwrite_without_force(cli, tmp_path):
    # Fails before any network access.
    existing = tmp_path / "solc-existing"
    existing.write_text("", encoding="utf-8")
    proc = cli("fetch", "v0.8.37", "--output", existing, check=False)
    assert proc.returncode == 1
    assert "refusing to overwrite" in proc.stderr
