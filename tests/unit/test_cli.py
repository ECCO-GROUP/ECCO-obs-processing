import runpy
import sys
from importlib.metadata import entry_points, version

import pytest

from ecco_obs.cli import main


def test_version_flag_prints_installed_version(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exc:
        main(["--version"])
    assert exc.value.code == 0
    assert capsys.readouterr().out.strip() == f"ecco-obs {version('ecco-obs')}"


def test_console_script_points_at_main() -> None:
    (script,) = entry_points(group="console_scripts", name="ecco-obs")
    assert script.load() is main


def test_python_dash_m_runs_main(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(sys, "argv", ["ecco-obs", "--version"])
    with pytest.raises(SystemExit) as exc:
        runpy.run_module("ecco_obs", run_name="__main__")
    assert exc.value.code == 0
    assert capsys.readouterr().out.strip() == f"ecco-obs {version('ecco-obs')}"


def test_no_arguments_prints_usage_and_fails(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exc:
        main([])
    assert exc.value.code == 2
    assert "usage: ecco-obs" in capsys.readouterr().err
