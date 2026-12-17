import json
from concurrent.futures import ProcessPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from event_watchdog.api.app import create_app
from event_watchdog.core.config import Settings
from event_watchdog.evaluation.harness import EvalPlan, eval_settings, run_seed
from event_watchdog.evaluation.metrics import MATCH_GRACE, Fired, merge, score
from event_watchdog.evaluation.report import pooled, save_run, write_files
from event_watchdog.generator.incidents import make_incident

T0 = datetime(2026, 1, 5, tzinfo=UTC)


def at(minutes: float, service: str = "payments") -> Fired:
    return Fired(service, T0 + timedelta(minutes=minutes))


def test_scoring_rules() -> None:
    events = [
        make_incident(0, "dependency_timeout", "payments", T0, 600),  # also affects checkout
        make_incident(1, "error_spike", "auth", T0 + timedelta(hours=1), 600),
        make_incident(2, "error_blip", "gateway", T0 + timedelta(hours=2), 5),
    ]
    result = score(
        [
            at(0),  # at the start, so not caused by the incident: false
            at(3, "checkout"),  # the knock-on service counts
            at(4),
            at(121, "gateway"),  # false, caused by the blip
            at(5, "inventory"),  # wrong service: false
        ],
        events,
    )
    assert (result["alerts"], result["correct_alerts"], result["false_alerts"]) == (5, 2, 3)
    assert result["false_from_noise"] == 1
    assert result["precision"] == 0.4
    assert (result["caught"], result["incidents"], result["recall"]) == (1, 2, 0.5)
    assert result["mean_delay_s"] == 180  # the first correct alert, not the average of all
    assert result["delays_s"] == {"I000": 180.0, "I001": None}


def test_scoring_grace_period_and_no_alerts() -> None:
    incident = make_incident(0, "error_spike", "auth", T0, 600)
    edge = incident.end + MATCH_GRACE
    assert score([Fired("auth", edge)], [incident])["caught"] == 1
    assert score([Fired("auth", edge + timedelta(seconds=1))], [incident])["caught"] == 0
    silent = score([], [incident])
    assert (silent["precision"], silent["recall"], silent["mean_delay_s"]) == (None, 0.0, None)


def test_merge_keeps_the_first_of_back_to_back_windows_per_service() -> None:
    kept = merge([at(1), at(2), at(2, "auth"), at(3), at(5)], 60)
    assert kept == [at(1), at(2, "auth"), at(5)]


@pytest.fixture(scope="module")
def small_run() -> dict:
    """A short day with fewer trees, to keep the test fast. Not the published configuration."""
    return run_seed(SMALL_PLAN, SMALL_SETTINGS)


SMALL_PLAN = EvalPlan(seed=3, hours=6.6, repeats=1, blips=0, surges=1)
SMALL_SETTINGS = Settings(_env_file=None, iforest_trees=10)


def test_same_seed_gives_the_same_numbers(small_run: dict) -> None:
    # A second process has different string hashing, which would expose set-order dependence.
    with ProcessPoolExecutor(max_workers=1) as pool:
        again = pool.submit(run_seed, SMALL_PLAN, SMALL_SETTINGS).result()
    assert json.dumps(again) == json.dumps(small_run)
    assert small_run["watchdog"]["incidents"] == 5
    assert small_run["windows"] > 1900


def test_results_reach_files_database_api_and_dashboard(
    small_run: dict, settings: Settings, tmp_path: Path
) -> None:
    results = {"settings": eval_settings(settings), "main": small_run, "checks": [small_run]}
    report, data = write_files(results, tmp_path / "out")
    assert json.loads(data.read_text(encoding="utf-8")) == json.loads(json.dumps(results))
    text = report.read_text(encoding="utf-8")
    assert "seed 3" in text and "## Limits" in text

    app = create_app(settings)
    with TestClient(app) as client:
        assert client.get("/api/v1/eval/latest").status_code == 404
        save_run(app.state.sessionmaker, results)
        latest = client.get("/api/v1/eval/latest").json()
        assert latest["seed"] == 3
        assert latest["watchdog"]["alerts"] == small_run["watchdog"]["alerts"]
        page = client.get("/evaluation").text
        assert "Main run: seed 3" in page
        assert "Check runs: seeds 3" in page


def test_pooled_totals_average_over_incidents(small_run: dict) -> None:
    total = pooled([small_run, small_run], "baseline")
    assert total["alerts"] == 2 * small_run["baseline"]["alerts"]
    assert total["precision"] == pytest.approx(small_run["baseline"]["precision"], abs=1e-4)
