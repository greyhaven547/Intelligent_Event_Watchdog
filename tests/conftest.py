from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from event_watchdog.api.app import create_app
from event_watchdog.core.config import Settings
from event_watchdog.core.db import init_db, make_engine, make_sessionmaker


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    db = (tmp_path / "test.db").as_posix()
    return Settings(_env_file=None, database_url=f"sqlite:///{db}", log_level="WARNING")


@pytest.fixture
def client(settings: Settings) -> Iterator[TestClient]:
    with TestClient(create_app(settings)) as c:
        yield c


@pytest.fixture
def session(settings: Settings) -> Iterator[Session]:
    engine = make_engine(settings.database_url)
    init_db(engine)
    s = make_sessionmaker(engine)()
    try:
        yield s
    finally:
        s.close()
        engine.dispose()
