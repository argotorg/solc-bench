import pytest

from solc_bench.config import load_benchmarks


def write_suite(root, top_level, included):
    (root / "benchmarks.toml").write_text(top_level, encoding="utf-8")
    (root / "sub").mkdir()
    (root / "sub" / "benchmarks.toml").write_text(included, encoding="utf-8")


def test_include_may_reuse_a_top_level_name(tmp_path):
    write_suite(tmp_path, 'include = ["sub"]\n[foo]\n', "[foo]\n")
    assert list(load_benchmarks(tmp_path)) == ["foo", "sub/foo"]


def test_include_rejects_duplicate_names(tmp_path):
    write_suite(tmp_path, 'include = ["sub", "./sub"]\n', "[foo]\n")
    with pytest.raises(ValueError, match="duplicate benchmark name 'sub/foo'"):
        load_benchmarks(tmp_path)


@pytest.mark.parametrize(
    "non_test_paths, problem",
    [
        ('"src/"', "must be a list of source paths"),
        ("[1]", "must be a list of source paths"),
        ("[]", "needs a path that does not start with '!'"),
        ('["!src/mocks/"]', "needs a path that does not start with '!'"),
        ('["src/", "!"]', "has an empty path"),
        ('["src/", ""]', "has an empty path"),
    ],
)
def test_malformed_non_test_paths_are_rejected(tmp_path, non_test_paths, problem):
    (tmp_path / "benchmarks.toml").write_text(
        f"[foo]\nnon_test_paths = {non_test_paths}\n", encoding="utf-8"
    )
    with pytest.raises(ValueError, match=f"'foo': non_test_paths {problem}"):
        load_benchmarks(tmp_path)


def test_dot_is_a_valid_non_test_path(tmp_path):
    (tmp_path / "benchmarks.toml").write_text('[foo]\nnon_test_paths = ["."]\n', encoding="utf-8")
    assert load_benchmarks(tmp_path)["foo"]["non_test_paths"] == ["."]


def test_non_test_paths_are_kept(tmp_path):
    (tmp_path / "benchmarks.toml").write_text(
        '[foo]\nnon_test_paths = ["src/", "!src/mocks/"]\n', encoding="utf-8"
    )
    assert load_benchmarks(tmp_path)["foo"]["non_test_paths"] == ["src/", "!src/mocks/"]
