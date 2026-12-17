import socket
from pathlib import Path

import pytest
import uvicorn
from fastapi.testclient import TestClient

from event_watchdog import cli
from event_watchdog.api.app import create_app
from event_watchdog.core.config import Settings, get_settings
from event_watchdog.demo import demo_env, reset_database

RESULTS = Path(__file__).parents[1] / "docs" / "eval-results.json"


@pytest.fixture
def clean_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Run in an empty folder; undo the variables the command sets."""
    monkeypatch.chdir(tmp_path)
    for key in (*demo_env(Path("x")), "WATCHDOG_LOG_LEVEL", "WATCHDOG_WEBHOOK_URL"):
        monkeypatch.setenv(key, "")  # registers the original value for the undo
        monkeypatch.delenv(key)
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def test_demo_starts_the_app_with_demo_settings(
    clean_env: None, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    started: list[tuple[int, Settings]] = []
    monkeypatch.setattr(
        uvicorn, "run", lambda *_, **kw: started.append((kw["port"], get_settings()))
    )
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]

    assert cli.main(["demo", "--port", str(port)]) == 0

    assert f"http://127.0.0.1:{port}\n" in capsys.readouterr().out
    used_port, settings = started[0]
    assert used_port == port
    assert settings.live_generator and settings.worker_enabled
    assert settings.effective_window_seconds == 5
    assert settings.effective_backfill_hours > 0
    assert settings.database_url == "sqlite:///data/demo.db"
    assert settings.webhook_url == f"http://127.0.0.1:{port}/api/v1/sim/webhook-sink"
    assert Path("data/demo.db").is_file()


def test_demo_refuses_a_port_in_use_and_keeps_the_database(
    clean_env: None, capsys: pytest.CaptureFixture[str]
) -> None:
    db = Path("data/demo.db")
    db.parent.mkdir()
    db.write_text("in use by another demo")
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        s.listen()
        assert cli.main(["demo", "--port", str(s.getsockname()[1])]) == 1
    assert "already in use" in capsys.readouterr().out
    assert db.read_text() == "in use by another demo"


def test_reset_replaces_old_data_and_loads_the_last_evaluation(tmp_path: Path) -> None:
    db = tmp_path / "demo.db"
    db.write_text("old data")
    reset_database(db, RESULTS)
    app = create_app(
        Settings(_env_file=None, database_url=f"sqlite:///{db.as_posix()}", log_level="WARNING")
    )
    with TestClient(app) as client:
        assert client.get("/api/v1/services").json() == []
        assert client.get("/api/v1/eval/latest").json()["seed"] == 42
        page = client.get("/evaluation").text
    assert "Loaded from" in page and "eval-results.json" in page


def test_reset_without_evaluation_results(tmp_path: Path) -> None:
    db = tmp_path / "demo.db"
    reset_database(db, tmp_path / "missing.json")
    app = create_app(
        Settings(_env_file=None, database_url=f"sqlite:///{db.as_posix()}", log_level="WARNING")
    )
    with TestClient(app) as client:
        assert client.get("/api/v1/eval/latest").status_code == 404
