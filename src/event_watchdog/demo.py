"""Setup for `watchdog demo`: a fresh database and the demo settings."""

import json
import socket
from pathlib import Path

from event_watchdog.core.db import init_db, make_engine, make_sessionmaker
from event_watchdog.evaluation.report import RESULTS, save_run

DEMO_DB = Path("data/demo.db")  # never the normal database: the demo deletes this one


def port_free(host: str, port: int) -> bool:
    """True if nothing answers on the port."""
    target = "127.0.0.1" if host == "0.0.0.0" else host
    try:
        socket.create_connection((target, port), timeout=1).close()
    except OSError:
        return True
    return False


def demo_env(db: Path) -> dict[str, str]:
    """Settings the demo needs, whatever .env says."""
    return {
        "WATCHDOG_DATABASE_URL": f"sqlite:///{db.as_posix()}",
        "WATCHDOG_DEMO_MODE": "true",
        "WATCHDOG_LIVE_GENERATOR": "true",
        "WATCHDOG_WORKER_ENABLED": "true",
    }


def reset_database(db: Path, results: Path = Path("docs") / RESULTS) -> None:
    """Start empty, because history is loaded again on every start. The last evaluation is copied
    in from its results file so the Evaluation page has something to show."""
    for suffix in ("", "-wal", "-shm"):
        db.with_name(db.name + suffix).unlink(missing_ok=True)
    engine = make_engine(f"sqlite:///{db.as_posix()}")
    try:
        init_db(engine)
        if results.is_file():
            data = json.loads(results.read_text(encoding="utf-8"))
            save_run(make_sessionmaker(engine), data, source=results.as_posix())
    finally:
        engine.dispose()
