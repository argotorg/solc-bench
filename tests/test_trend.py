"""`trend`: geomean Δ% of each metric across result files, relative to the first."""

import json
import sys

import pytest

from solc_bench import cli
from solc_bench.results import ResultFile
from solc_bench.trend import compute_trend, missing_benchmarks, missing_metrics, run_labels


def result_file(cpu_times, solc_version="0.8.35+commit.47b9dedd.Linux.g++"):
    """A result file measuring only cpu_time: cpu_times[benchmark][pipeline] = mean."""
    return {
        "solc_version": solc_version,
        "iterations": 1,
        "results": {
            benchmark: {
                pipeline: {"cpu_time": {"values": [t], "median": t, "mean": t}}
                for pipeline, t in pipelines.items()
            }
            for benchmark, pipelines in cpu_times.items()
        },
    }


def runs(*files):
    return [ResultFile.model_validate(f) for f in files]


def test_geomean_weighs_benchmarks_equally():
    (series,) = compute_trend(runs(
        result_file({"a": {"evmasm": 1.0}, "b": {"evmasm": 10.0}}),
        result_file({"a": {"evmasm": 0.5}, "b": {"evmasm": 20.0}}),
        result_file({"a": {"evmasm": 0.9}, "b": {"evmasm": 9.0}}),
    ))
    assert (series.metric, series.pipeline, series.n) == ("cpu_time", "evmasm", 2)
    assert series.geomean_pct == [0.0, 0.0, -10.0]
    assert series.q1_pct == [0.0, -12.5, -10.0]
    assert series.q3_pct == [0.0, 62.5, -10.0]


def test_only_benchmarks_every_file_has_count():
    files = runs(
        result_file({"a": {"evmasm": 1.0}, "gone": {"evmasm": 1.0}}),
        result_file({"a": {"evmasm": 2.0}, "new": {"evmasm": 1.0}}),
    )
    (series,) = compute_trend(files)
    assert series.n == 1
    assert series.geomean_pct == [0.0, 100.0]
    assert missing_benchmarks(files) == [[("new", "evmasm")], [("gone", "evmasm")]]


def test_non_positive_values_have_no_ratio():
    (series,) = compute_trend(runs(
        result_file({"a": {"evmasm": 1.0}, "zero": {"evmasm": 0.0}}),
        result_file({"a": {"evmasm": 2.0}, "zero": {"evmasm": 1.0}}),
    ))
    assert series.n == 1


def test_each_pipeline_is_its_own_series():
    series = compute_trend(runs(
        result_file({"a": {"evmasm": 1.0, "ir": 1.0}}),
        result_file({"a": {"evmasm": 2.0, "ir": 0.5}}),
    ))
    assert {s.pipeline: s.geomean_pct for s in series} == {"evmasm": [0.0, 100.0], "ir": [0.0, -50.0]}


@pytest.mark.parametrize("versions, labels", [
    (["0.8.35+commit.47b9dedd.Linux.g++", "0.8.36-ci.2026.7.9+commit.8a079791.Linux.g++"],
     ["0.8.35", "0.8.36"]),
    (["0.8.39+commit.ce47f2c8.Linux.g++", "0.9.0-pre.1+commit.11111111.Linux.g++"],
     ["0.8.39", "0.9.0-pre.1"]),
    (["0.9.0-ci.2026.11.1+commit.aaaaaaaa.Linux.g++", "0.9.0-ci.2026.12.1+commit.bbbbbbbb.Linux.g++"],
     ["0.9.0@aaaaaaaa", "0.9.0@bbbbbbbb"]),
    (["0.8.35+commit.47b9dedd.Linux.g++", "0.8.35+commit.47b9dedd.Linux.g++"],
     ["0.8.35@47b9dedd#1", "0.8.35@47b9dedd#2"]),
])
def test_labels_come_from_the_solc_version(versions, labels):
    assert run_labels(runs(*(result_file({}, v) for v in versions))) == labels


def test_versions_a_short_label_cannot_tell_apart_are_an_error():
    files = runs(result_file({}, "0.9.0-ci.2026.11.1"), result_file({}, "0.9.0-ci.2026.12.1"))
    with pytest.raises(ValueError, match="0.9.0-ci.2026.11.1, 0.9.0-ci.2026.12.1 apart"):
        run_labels(files)


def test_identical_versions_without_a_commit_are_numbered():
    assert run_labels(runs(result_file({}, "0.9.0"), result_file({}, "0.9.0"))) == ["0.9.0#1", "0.9.0#2"]


def test_metrics_some_file_lacks_are_reported():
    with_gas = result_file({"a": {"evmasm": 1.0}, "b": {"evmasm": 1.0}})
    for pipelines in with_gas["results"].values():
        pipelines["evmasm"]["gas_used"] = {"values": [5], "median": 5, "mean": 5}
    without_gas = result_file({"a": {"evmasm": 2.0}})
    assert missing_metrics(runs(without_gas, with_gas)) == [{("gas_used", "evmasm"): 1}, {}]


@pytest.fixture
def trend_cli(tmp_path, monkeypatch, capsys):
    """Run `solc-bench trend`. A dict is written to results-<position>.json; a
    (label, dict, pipeline) triple is passed as LABEL=PATH:PIPELINE, None parts left out."""

    def run(*args):
        argv = ["solc-bench", "trend"]
        for position, arg in enumerate(args):
            label, data, pipeline = arg if isinstance(arg, tuple) else (None, arg, None)
            if isinstance(data, dict):
                path = tmp_path / f"results-{position}.json"
                path.write_text(json.dumps(data), encoding="utf-8")
                data = path
            argv.append(f"{label + '=' if label else ''}{data}{':' + pipeline if pipeline else ''}")
        monkeypatch.setattr(sys, "argv", argv)
        code = cli.main()
        captured = capsys.readouterr()
        return code, captured.out, captured.err

    return run


OLD = result_file({"a": {"evmasm": 1.0, "ir": 1.0}})
NEW = result_file(
    {"a": {"evmasm": 0.8, "ir": 2.0}},
    solc_version="0.9.0-ci.2026.12.1+commit.ee7cc902.Linux.g++",
)


def test_table_has_a_column_per_later_file(trend_cli):
    code, out, _ = trend_cli(OLD, ("develop", NEW, "evmasm"))
    assert code == 0
    header, _, row = out.splitlines()[-3:]
    assert header.split() == ["Metric", "n", "develop"]
    assert row.split() == ["cpu_time", "1", "-20.0%"]


def test_missing_benchmarks_are_listed_and_left_out(trend_cli):
    code, out, err = trend_cli(OLD, ("develop", result_file({"a": {"evmasm": 0.8}}), None))
    assert code == 0
    assert out.splitlines()[-1].split() == ["cpu_time", "1", "-20.0%"]
    assert "develop lacks 1 result(s) other files have, left out of every column: a (ir)" in err


def test_missing_metrics_are_listed(trend_cli):
    with_gas = result_file({"a": {"evmasm": 1.0}})
    with_gas["results"]["a"]["evmasm"]["gas_used"] = {"values": [5], "median": 5, "mean": 5}
    code, out, err = trend_cli(OLD, ("develop", with_gas, None))
    assert code == 0
    assert "0.8.35 lacks metrics other files have, left out of those metrics' rows: gas_used (evmasm, 1 benchmark(s))" in err


def test_a_different_host_is_a_warning_naming_the_file(trend_cli):
    other_host = {**NEW, "hardware": {"hostname": "elsewhere"}}
    code, out, _ = trend_cli(OLD, ("develop", other_host, None))
    assert code == 0
    assert "WARNING: 0.8.35 and develop measured on different hosts" in out
    assert "host: 0.8.35=None develop='elsewhere'" in out


def test_labels_must_differ(trend_cli):
    code, _, err = trend_cli(("x", OLD, None), ("x", NEW, None))
    assert code == 1
    assert "column labels must differ, got more than once: x" in err


def test_default_labels_ignore_files_given_a_label(trend_cli):
    code, out, _ = trend_cli(OLD, ("rebuild", OLD, None))
    assert code == 0
    assert out.splitlines()[0].split()[0] == "0.8.35"


def test_files_must_name_the_same_pipeline(trend_cli):
    code, _, err = trend_cli((None, OLD, "evmasm"), (None, NEW, "ir"))
    assert code == 1
    assert "trend follows one pipeline across files, got evmasm, ir" in err


def test_one_file_is_not_a_trend(trend_cli):
    code, _, err = trend_cli(OLD)
    assert code == 1
    assert "at least two result files" in err


def test_an_existing_file_with_an_equals_sign_is_not_split(trend_cli, tmp_path):
    path = tmp_path / "a=b.json"
    path.write_text(json.dumps(OLD), encoding="utf-8")
    code, out, _ = trend_cli(path, NEW)
    assert code == 0
    assert "0.8.35" in out


def test_an_existing_file_with_an_equals_sign_takes_a_pipeline(trend_cli, tmp_path):
    path = tmp_path / "a=b.json"
    path.write_text(json.dumps(OLD), encoding="utf-8")
    code, out, _ = trend_cli((None, path, "evmasm"), NEW)
    assert code == 0
    assert out.splitlines()[-1].split() == ["cpu_time", "1", "-20.0%"]


def test_plot_dir_gets_one_png_per_metric(trend_cli, tmp_path):
    pytest.importorskip("seaborn")
    code, _, _ = trend_cli(OLD, NEW, "--plot-dir", str(tmp_path / "plots"))
    assert code == 0
    assert [p.name for p in (tmp_path / "plots").iterdir()] == ["cpu_time.png"]


def test_plot_handles_one_pipeline_and_long_labels(trend_cli, tmp_path):
    pytest.importorskip("seaborn")
    code, _, _ = trend_cli(
        ("a-rather-long-label", OLD, "evmasm"), ("another-long-label", NEW, None),
        "--plot-dir", str(tmp_path / "plots"),
    )
    assert code == 0
    assert (tmp_path / "plots" / "cpu_time.png").exists()


def test_plot_handles_more_pipelines_than_colors(tmp_path):
    pytest.importorskip("seaborn")
    from solc_bench.plot import plot_trend
    pipelines = {f"p{i}": 1.0 + i for i in range(6)}
    series = compute_trend(runs(result_file({"a": pipelines}), result_file({"a": pipelines})))
    assert len(plot_trend(["x", "y"], series, tmp_path)) == 1
