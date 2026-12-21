"""The suite's own layout rules, exercised against a throwaway test tree."""

from pathlib import Path

import pytest

CONFTEST = (Path(__file__).parents[1] / "conftest.py").read_text()

INI = """
[pytest]
addopts = --strict-markers -m "not live"
markers =
    unit: fast, no I/O beyond tmp_path
    integration: real files, real SQLite, no network
    live: hits real providers; run weekly, never in PR CI
"""


@pytest.fixture
def tree(pytester: pytest.Pytester) -> pytest.Pytester:
    pytester.makeini(INI)
    (pytester.path / "tests").mkdir()
    (pytester.path / "tests" / "conftest.py").write_text(CONFTEST)
    return pytester


def _write(pytester: pytest.Pytester, rel: str, body: str = "def test_x():\n    pass\n") -> None:
    path = pytester.path / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body)


def test_directory_sets_the_marker(tree: pytest.Pytester) -> None:
    _write(tree, "tests/unit/test_a.py")
    _write(tree, "tests/integration/test_b.py")
    result = tree.runpytest("-m", "integration")
    result.assert_outcomes(passed=1, deselected=1)


def test_live_is_deselected_by_default(tree: pytest.Pytester) -> None:
    _write(tree, "tests/unit/test_a.py")
    _write(tree, "tests/live/test_b.py")
    result = tree.runpytest()
    result.assert_outcomes(passed=1, deselected=1)


def test_test_outside_a_marker_directory_fails_collection(tree: pytest.Pytester) -> None:
    _write(tree, "tests/test_loose.py")
    result = tree.runpytest()
    assert result.ret != 0
    result.stderr.fnmatch_lines(["*test_loose.py*not under tests/unit, tests/integration*"])


def test_unregistered_marker_fails(tree: pytest.Pytester) -> None:
    _write(
        tree,
        "tests/unit/test_a.py",
        "import pytest\n\n@pytest.mark.slow\ndef test_x():\n    pass\n",
    )
    result = tree.runpytest()
    assert result.ret != 0
    result.stdout.fnmatch_lines(["*'slow' not found in `markers`*"])
