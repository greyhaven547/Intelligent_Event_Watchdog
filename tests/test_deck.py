import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from event_watchdog import cli


def test_deck_exports_a_pdf_next_to_the_source(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    source = tmp_path / "slides.md"
    source.write_text("# Hello")
    calls: list[list[str]] = []
    monkeypatch.setattr(shutil, "which", lambda name: f"/bin/{name}.cmd")
    monkeypatch.setattr(
        subprocess, "run", lambda cmd, **_: calls.append(cmd) or SimpleNamespace(returncode=0)
    )
    assert cli.main(["deck", str(source)]) == 0
    assert calls[0][0] == "/bin/npx.cmd"
    assert "--no-stdin" in calls[0]
    assert calls[0][-3:] == [str(source), "-o", str(tmp_path / "slides.pdf")]
    assert "wrote" in capsys.readouterr().out


def test_deck_explains_what_is_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["deck", str(tmp_path / "none.md")]) == 1
    assert "not found" in capsys.readouterr().out
    source = tmp_path / "slides.md"
    source.write_text("# Hello")
    monkeypatch.setattr(shutil, "which", lambda _: None)
    assert cli.main(["deck", str(source)]) == 1
    assert "Node.js" in capsys.readouterr().out
