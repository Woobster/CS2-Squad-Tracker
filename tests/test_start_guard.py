"""Someone who downloads GitHub's "Code > Download ZIP" (no wheels) gets a clear message
instead of "No module named 'uvicorn'" (bug report 2026-11-29)."""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import install_wheels  # noqa: E402


def test_install_wheels_fails_without_wheels(tmp_path, capsys):
    (tmp_path / "wheels").mkdir()
    rc = install_wheels.main(["x", str(tmp_path / "wheels"), str(tmp_path / "site")])
    assert rc != 0
    assert "Releases" in capsys.readouterr().out


def test_install_wheels_fails_when_folder_missing(tmp_path):
    rc = install_wheels.main(["x", str(tmp_path / "nope"), str(tmp_path / "site")])
    assert rc != 0


def test_start_bat_checks_for_wheels_before_starting():
    bat = (ROOT / "Start.bat").read_text(encoding="utf-8")
    guard = bat.index('if not exist "%~dp0wheels\\"')
    assert guard < bat.index("runtime\\.ready")
    assert "Download ZIP" in bat and "Releases" in bat


def test_readme_warns_about_code_button():
    assert "Download ZIP" in (ROOT / "README.md").read_text(encoding="utf-8")


def test_normal_run_never_reaches_the_message():
    bat = (ROOT / "Start.bat").read_text(encoding="utf-8")
    before = bat[:bat.index("\n:source_code")].rstrip().splitlines()
    assert before[-1].strip().lower().startswith("exit /b")
