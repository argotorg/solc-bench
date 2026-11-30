"""`compare` on two files with FILE:PIPELINE: which side each result is read from."""

import json
import sys

import pytest

from solc_bench import cli
from solc_bench.compare import compare_pipelines
from solc_bench.results import ResultFile

OLD_SOLC = "0.8.35+commit.47b9dedd.Linux.g++"
NEW_SOLC = "0.8.36+commit.11111111.Linux.g++"


def result_file(benchmarks, solc_version=OLD_SOLC, hostname="host-a"):
    """A result file measuring only creation_size: benchmarks[benchmark][pipeline] = size."""
    return {
        "solc_version": solc_version,
        "timestamp": "2026-10-01T12:00:00+00:00",
        "iterations": 2,
        "hardware": {"hostname": hostname},
        "results": {
            benchmark: {
                pipeline: {"creation_size": {"values": [size, size], "median": size, "mean": size}}
                for pipeline, size in pipelines.items()
            }
            for benchmark, pipelines in benchmarks.items()
        },
    }


# Every (file, pipeline) pair has its own size, so a comparison that read a
# side from the wrong file or the wrong pipeline shows up in the means.
FIRST = result_file({"C": {"evmasm": 100, "ir": 200}})
SECOND = result_file({"C": {"evmasm": 1000, "ir": 2000}}, solc_version=NEW_SOLC)


def test_benchmarks_without_both_sides_are_skipped():
    first = result_file({"both": {"evmasm": 1}, "ref-only": {"evmasm": 1}, "wrong-side": {"ir": 1}})
    second = result_file({"both": {"ir": 2}, "target-only": {"ir": 2}, "wrong-side": {"evmasm": 2}})
    result = compare_pipelines(
        ResultFile.model_validate(first), "evmasm", ResultFile.model_validate(second), "ir"
    )
    assert list(result.benchmarks) == ["both"]


@pytest.fixture
def compare_cli(tmp_path, monkeypatch, capsys):
    """Run `solc-bench compare`. A dict argument is written to results-<position>.json
    and passed as that path; a (dict, pipeline) pair is passed as PATH:PIPELINE.
    """

    def run(*args):
        argv = ["solc-bench", "compare"]
        for position, arg in enumerate(args):
            pipeline = None
            if isinstance(arg, tuple):
                arg, pipeline = arg
            if isinstance(arg, dict):
                path = tmp_path / f"results-{position}.json"
                path.write_text(json.dumps(arg), encoding="utf-8")
                arg = path
            argv.append(f"{arg}:{pipeline}" if pipeline else str(arg))
        monkeypatch.setattr(sys, "argv", argv)
        code = cli.main()
        captured = capsys.readouterr()
        return code, captured.out, captured.err

    return run


def creation_size(cmp_json):
    return json.loads(cmp_json.read_text(encoding="utf-8"))["benchmarks"]["C"]


def test_two_pipelines_take_the_first_file_as_baseline(compare_cli, tmp_path):
    cmp_json = tmp_path / "cmp.json"
    code, out, _ = compare_cli((FIRST, "evmasm"), (SECOND, "ir"), "--output", cmp_json)
    assert code == 0
    assert f"Ref:    evmasm, solc {OLD_SOLC} n=2" in out
    assert f"Target: ir, solc {NEW_SOLC} n=2" in out
    # The table has one column per pipeline, target first.
    header, _, row = (line.split() for line in out.splitlines()[-3:])
    assert header == ["Benchmark", "Metric", "ir", "evmasm", "Δ%", "winner"]
    assert row == ["C", "creation_size", "2,000", "100", "+1900.0%", "evmasm"]

    result = json.loads(cmp_json.read_text(encoding="utf-8"))
    assert result["mode"] == "cross-pipeline"
    assert (result["ref_pipeline"], result["target_pipeline"]) == ("evmasm", "ir")
    assert result["ref"]["solc_version"] == OLD_SOLC
    assert result["target"]["solc_version"] == NEW_SOLC
    assert "solc_version" not in result
    size = result["benchmarks"]["C"]["creation_size"]
    assert (size["ref_mean"], size["target_mean"]) == (100, 2000)


def test_two_pipelines_follow_the_file_order_not_the_pipeline_names(compare_cli, tmp_path):
    # Same two results as above with the files swapped: now ir of SECOND is the baseline.
    cmp_json = tmp_path / "cmp.json"
    code, out, _ = compare_cli((SECOND, "ir"), (FIRST, "evmasm"), "--output", cmp_json)
    assert code == 0
    assert f"Ref:    ir, solc {NEW_SOLC} n=2" in out
    assert f"Target: evmasm, solc {OLD_SOLC} n=2" in out
    size = creation_size(cmp_json)["creation_size"]
    assert (size["ref_mean"], size["target_mean"], size["delta_pct"]) == (2000, 100, -95.0)


@pytest.mark.parametrize("selection", ["both", "baseline", "target"])
def test_same_pipeline_is_a_cross_version_comparison_of_only_that_pipeline(
    compare_cli, tmp_path, selection
):
    # A pipeline named for one file only is read from both.
    files = {
        "both": [(FIRST, "ir"), (SECOND, "ir")],
        "baseline": [(FIRST, "ir"), SECOND],
        "target": [FIRST, (SECOND, "ir")],
    }[selection]
    cmp_json = tmp_path / "cmp.json"
    code, out, _ = compare_cli(*files, "--output", cmp_json)
    assert code == 0
    assert f"Baseline: {OLD_SOLC} n=2" in out
    assert f"Target:   {NEW_SOLC} n=2" in out

    result = json.loads(cmp_json.read_text(encoding="utf-8"))
    assert result["mode"] == "cross-version"
    assert list(result["benchmarks"]["C"]) == ["ir"]
    size = result["benchmarks"]["C"]["ir"]["creation_size"]
    assert (size["baseline_mean"], size["target_mean"]) == (200, 2000)


def test_a_pipeline_missing_from_its_file_says_what_the_file_holds(compare_cli, tmp_path):
    code, out, err = compare_cli((FIRST, "ir-ssacfg"), (SECOND, "ir"))
    assert code == 1
    assert out == ""
    assert f"{tmp_path / 'results-0.json'} has no ir-ssacfg results (it holds: evmasm, ir)" in err


@pytest.mark.parametrize(
    "pipelines, message",
    [
        (("evmasm", "ir"), "no benchmark has both evmasm results in"),
        (("ir", "ir"), "no benchmark has results for the same pipeline in both"),
    ],
)
def test_no_common_benchmark_is_an_error(compare_cli, pipelines, message):
    first = result_file({"A": {"evmasm": 1, "ir": 1}})
    second = result_file({"B": {"evmasm": 2, "ir": 2}})
    code, out, err = compare_cli((first, pipelines[0]), (second, pipelines[1]))
    assert code == 1
    assert out == ""
    assert message in err


def test_one_file_given_twice_compares_two_of_its_pipelines(compare_cli, tmp_path):
    results = tmp_path / "results.json"
    results.write_text(json.dumps(FIRST), encoding="utf-8")
    code, out, _ = compare_cli(f"{results}:evmasm", f"{results}:ir")
    assert code == 0
    assert "WARNING" not in out
    assert out.splitlines()[-1].split() == ["C", "creation_size", "200", "100", "+100.0%", "evmasm"]


def test_an_existing_file_with_a_colon_in_its_name_is_not_split(compare_cli, tmp_path):
    odd = tmp_path / "run:ir"
    odd.write_text(json.dumps(FIRST), encoding="utf-8")
    cmp_json = tmp_path / "cmp.json"
    code, _, _ = compare_cli(odd, SECOND, "--output", cmp_json)
    assert code == 0
    assert set(creation_size(cmp_json)) == {"evmasm", "ir"}

    # ... and can still be given a pipeline.
    code, _, _ = compare_cli(f"{odd}:evmasm", SECOND, "--output", cmp_json)
    assert code == 0
    assert set(creation_size(cmp_json)) == {"evmasm"}


def test_two_pipelines_warn_about_differing_hosts(compare_cli):
    other_host = result_file({"C": {"ir": 2000}}, hostname="host-b")
    _, out, _ = compare_cli((FIRST, "evmasm"), (other_host, "ir"))
    assert "WARNING: ref and target measured on different hosts or postures:" in out
    assert "host: ref='host-a' target='host-b'" in out
