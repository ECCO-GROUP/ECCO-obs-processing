from pathlib import Path

import pytest

# A test's directory decides its marker, so a test cannot be filed as unit while touching the
# network. Anything outside these directories is a collection error.
MARKER_DIRS = ("unit", "integration", "live")


# tryfirst: markers must be in place before pytest applies `-m` deselection.
@pytest.hookimpl(tryfirst=True)
def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    tests_root = Path(__file__).parent
    for item in items:
        try:
            first = item.path.relative_to(tests_root).parts[0]
        except ValueError:
            continue
        if first not in MARKER_DIRS:
            raise pytest.UsageError(
                f"{item.path} is not under tests/unit, tests/integration, or tests/live"
            )
        item.add_marker(getattr(pytest.mark, first))
