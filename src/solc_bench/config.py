import sys
from pathlib import Path, PurePosixPath

import tomlkit

# Pipeline definitions: maps pipeline name to solc standard-json settings.
# Used to build the setting that override the standard-json input before compilation.
# TODO: support all Standard JSON Input settings.
PIPELINE_CONFIGS = {
    "evmasm": {
        "solc_settings": {
            "optimizer": {"enabled": True, "runs": 200},
            "viaIR": False,
        },
    },
    "ir": {
        "solc_settings": {
            "optimizer": {"enabled": True, "runs": 200},
            "viaIR": True,
        },
    },
    "ir-ssacfg": {
        "solc_settings": {
            "optimizer": {"enabled": True, "runs": 200},
            "viaIR": True,
            "viaSSACFG": True,
            "experimental": True,
        },
    },
}

DEFAULT_PIPELINES = list(PIPELINE_CONFIGS.keys())
RUN_PIPELINES = [*DEFAULT_PIPELINES, "ir-ethdebug"]

# Default basename for a run's result JSON when -o/--output-file is omitted.
DEFAULT_RESULT_FILENAME = "bench-results.json"


def load_benchmarks(benchmark_dir):
    """Load benchmark definitions from <benchmark_dir>/benchmarks.toml, merging in
    the benchmarks.toml of each subdirectory named in its top-level `include` list.
    """
    benchmark_dir = Path(benchmark_dir)
    toml_path = benchmark_dir / "benchmarks.toml"
    if not toml_path.is_file():
        raise FileNotFoundError(f"benchmarks.toml not found: {toml_path}")
    with toml_path.open("r", encoding="utf-8") as f:
        doc = tomlkit.load(f)

    includes = doc.pop("include", [])

    benchmarks = {}
    for name, entry in doc.items():
        entry["tags"] = _normalize_tags(name, entry.get("tags", []))
        if "non_test_paths" in entry:
            _check_non_test_paths(name, entry["non_test_paths"])
        benchmarks[name] = entry

    for include in includes:
        for name, entry in load_benchmarks(benchmark_dir / include).items():
            key = str(Path(include) / name)
            if key in benchmarks:
                raise ValueError(f"duplicate benchmark name '{key}' (found in {benchmark_dir / include})")
            benchmarks[key] = entry

    return benchmarks


def _check_non_test_paths(name, raw):
    """Reject a ``non_test_paths`` that is not a list of source files and
    directories with at least one entry that isn't a ``!`` exclusion."""
    if not isinstance(raw, list) or not all(isinstance(entry, str) for entry in raw):
        raise ValueError(f"'{name}': non_test_paths must be a list of source paths")
    if any(not PurePosixPath(entry.removeprefix("!")).parts for entry in raw):
        raise ValueError(f"'{name}': non_test_paths has an empty path")
    if all(entry.startswith("!") for entry in raw):
        raise ValueError(f"'{name}': non_test_paths needs a path that does not start with '!'")


def _normalize_tags(name, raw):
    """Coerce a benchmark's ``tags`` value to a clean list of lowercase strings."""
    if isinstance(raw, str):
        print(
            f"warning: '{name}' has tags as a string, "
            "treating as a single-element list",
            file=sys.stderr,
        )
        raw = [raw]
    elif not isinstance(raw, list):
        print(
            f"warning: '{name}' has tags of unsupported type "
            f"{type(raw).__name__}, ignoring",
            file=sys.stderr,
        )
        raw = []

    seen = set()
    out = []
    for item in raw:
        if not isinstance(item, str):
            continue
        cleaned = item.strip().lower()
        if not cleaned or cleaned in seen:
            continue
        seen.add(cleaned)
        out.append(cleaned)
    return out
