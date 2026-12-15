"""creation_size_no_tests and runtime_size_no_tests: which contracts they count."""

import json
from pathlib import Path

import pytest

from solc_bench.config import load_benchmarks
from solc_bench.solidity import (
    is_non_test_source,
    metrics_from_standard_json_output,
    unmatched_non_test_paths,
)

BENCHMARK_DIR = Path(__file__).resolve().parent.parent / "benchmark_data"


def contract(creation_bytes, runtime_bytes):
    return {
        "evm": {
            "bytecode": {"object": "00" * creation_bytes},
            "deployedBytecode": {"object": "00" * runtime_bytes},
        }
    }


# Every contract has its own power-of-ten size, so each sum names its contracts.
OUTPUT = {
    "contracts": {
        "src/Vault.sol": {"Vault": contract(1, 2), "VaultLib": contract(10, 20)},
        "src/mocks/VaultMock.sol": {"VaultMock": contract(100, 200)},
        "test/Vault.t.sol": {"VaultTest": contract(1_000, 2_000)},
        "lib/forge-std/src/Test.sol": {"Test": contract(10_000, 20_000)},
        # An interface has no bytecode.
        "src/IVault.sol": {"IVault": contract(0, 0)},
    }
}


def test_sizes_are_reported_with_and_without_tests():
    metrics = metrics_from_standard_json_output(OUTPUT, ["src/", "!src/mocks/"])
    assert metrics == {
        "creation_size": 11_111,
        "runtime_size": 22_222,
        "creation_size_no_tests": 11,
        "runtime_size_no_tests": 22,
    }


def test_without_non_test_paths_only_the_total_sizes_are_reported():
    assert metrics_from_standard_json_output(OUTPUT) == {
        "creation_size": 11_111,
        "runtime_size": 22_222,
    }


def test_no_tests_sizes_are_left_out_when_nothing_under_the_paths_has_bytecode():
    metrics = metrics_from_standard_json_output(OUTPUT, ["src/IVault.sol"])
    assert metrics == {"creation_size": 11_111, "runtime_size": 22_222}


@pytest.mark.parametrize(
    "source, non_test_paths, expected",
    [
        ("src/Vault.sol", ["src/"], True),
        ("src/Vault.sol", ["src"], True),
        ("src/a/b/Vault.sol", ["src/"], True),
        ("src/Vault.sol", ["src/Vault.sol"], True),
        ("test/Vault.t.sol", ["src/"], False),
        # A directory is matched as a whole path component.
        ("src-old/Vault.sol", ["src/"], False),
        ("src/VaultMock.sol", ["src/Vault"], False),
        # An exclusion wins, wherever it is listed.
        ("src/mocks/VaultMock.sol", ["src/", "!src/mocks/"], False),
        ("src/mocks/VaultMock.sol", ["!src/mocks/", "src/"], False),
        ("src/Vault.sol", ["src/", "!src/mocks/"], True),
        ("contracts/Vault.sol", ["src/", "contracts/"], True),
        # "." is every source.
        ("Vault.sol", ["."], True),
        ("lib/oz/ERC20.sol", ["."], True),
        ("test/Vault.t.sol", [".", "!test/"], False),
    ],
)
def test_is_non_test_source(source, non_test_paths, expected):
    assert is_non_test_source(source, non_test_paths) is expected


def test_unmatched_non_test_paths_names_the_entries_no_source_is_under():
    sources = ["src/Vault.sol", "src/mocks/VaultMock.sol", "test/Vault.t.sol"]
    assert unmatched_non_test_paths(sources, ["src/", "!src/mocks/"]) == []
    assert unmatched_non_test_paths(sources, ["src/", "contracts/", "!src/mock/"]) == [
        "contracts/", "!src/mock/",
    ]


SUITE_NON_TEST_PATHS = {
    name: config["non_test_paths"]
    for name, config in load_benchmarks(BENCHMARK_DIR).items()
    if "non_test_paths" in config
}


def test_the_suite_has_benchmarks_with_non_test_paths():
    assert SUITE_NON_TEST_PATHS


@pytest.mark.parametrize("name", SUITE_NON_TEST_PATHS)
def test_suite_non_test_paths_match_sources_of_their_input(name):
    sources = json.loads((BENCHMARK_DIR / f"{name}.json").read_text(encoding="utf-8"))["sources"]
    assert unmatched_non_test_paths(sources, SUITE_NON_TEST_PATHS[name]) == []
