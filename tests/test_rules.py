import json
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from threading import Thread

import pytest

from jobwatch import notify
from jobwatch.cli import render
from jobwatch.rules import Config, Problem, find_problems, load_config, unmatched
from jobwatch.source import CANCELLED, FAILED, SUCCEEDED, Job, Run, agent_datetime, agent_seconds, build

NOW = datetime(2026, 5, 4, 12)


def run(hours_ago, seconds=60, status=SUCCEEDED, message=""):
    return Run(NOW - timedelta(hours=hours_ago), seconds, status, message)


def kinds(job, **options):
    return [p.kind for p in find_problems([job], NOW, Config(jobs=[("*", options)]), 30)]


def test_msdb_formats():
    assert agent_datetime(20260105, 73005) == datetime(2026, 1, 5, 7, 30, 5)
    assert agent_datetime(20260105, 5) == datetime(2026, 1, 5, 0, 0, 5)
    assert agent_seconds(12345) == 5025
    assert agent_seconds(1000000) == 360000


def test_only_the_last_run_counts_as_failed():
    assert kinds(Job("a", runs=[run(2, status=FAILED), run(1)])) == []
    assert kinds(Job("a", runs=[run(2), run(1, status=FAILED)])) == ["failed"]
    assert kinds(Job("a", runs=[run(1, status=CANCELLED)])) == ["cancelled"]


def test_slow_needs_history_and_both_limits():
    quick = [run(h, 60) for h in (30, 20, 10)]
    long = [run(h, 3600) for h in (30, 20, 10)]
    since = NOW - timedelta(minutes=30)
    assert kinds(Job("a", running_since=since, runs=quick)) == ["slow"]
    assert kinds(Job("a", running_since=since, runs=long)) == []
    assert kinds(Job("a", running_since=since, runs=quick[:2])) == []
    assert kinds(Job("a", running_since=NOW - timedelta(minutes=5), runs=quick)) == []


def test_stale():
    assert kinds(Job("a", runs=[run(30)]), max_age_hours=26) == ["stale"]
    assert kinds(Job("a", runs=[run(25)]), max_age_hours=26) == []
    assert kinds(Job("a", runs=[run(27, 2 * 3600)]), max_age_hours=26) == []  # counted from the end of the run
    assert kinds(Job("a"), max_age_hours=26) == ["stale"]
    assert kinds(Job("a")) == []


def test_default_max_age_skips_jobs_without_a_schedule():
    config = Config()
    config.defaults["max_age_hours"] = 24
    jobs = [Job("manual", scheduled=False), Job("nightly")]
    assert [p.job for p in find_problems(jobs, NOW, config, 30)] == ["nightly"]


def test_disabled_job_matters_only_when_expected():
    assert kinds(Job("a", enabled=False), max_age_hours=26) == ["disabled"]
    assert kinds(Job("a", enabled=False, runs=[run(1, status=FAILED)])) == []


def test_step_error_replaces_the_general_message():
    history = [
        ("1", 1, "Load", FAILED, 20260504, 100000, 5, "File not found"),
        ("1", 0, "(Job outcome)", FAILED, 20260504, 100000, 5, "The job failed."),
        ("1", 0, "(Job outcome)", FAILED, 20260504, 110000, 5, "The job failed."),
        ("gone", 0, "(Job outcome)", FAILED, 20260504, 110000, 5, ""),
    ]
    jobs = build([("1", "Import", 1, 1)], [], history)
    assert [r.message for r in jobs[0].runs] == ["step 1 (Load): File not found", "The job failed."]


def test_config(tmp_path):
    config = load_config(Path(__file__).parent.parent / "examples" / "jobwatch.toml")
    assert config.options("DAILY stock")[0]["max_age_hours"] == 26
    assert unmatched([Job("Daily stock")], config) == ["Weekly sales import"]
    assert find_problems([Job("Test 1", runs=[run(1, status=FAILED)])], NOW, config, 30) == []
    for text, message in (("[jobs.a]\nmax_age = 1", "unknown option max_age"),
                          ("[defaults]\nslow_factor = 0", "positive"), ("[job]\n", "unknown section job")):
        (tmp_path / "c.toml").write_text(text)
        with pytest.raises(ValueError, match=message):
            load_config(tmp_path / "c.toml")


def test_only_changes_are_reported(tmp_path):
    state = tmp_path / "state.json"
    first = [Problem("a", "failed", "x"), Problem("b", "stale", "y")]
    assert notify.changes(first, notify.load_state(state)) == (first, [])
    notify.save_state(state, first)
    later = [Problem("a", "failed", "another time")]
    assert notify.changes(later, notify.load_state(state)) == ([], [("b", "stale")])


def test_webhook_payload():
    received = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            received.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
            self.send_response(200)
            self.end_headers()

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    Thread(target=server.handle_request, daemon=True).start()
    message = notify.text("db1", [Problem("a", "failed", "x")], [("b", "stale")])
    notify.send(f"http://127.0.0.1:{server.server_port}/", message)
    server.server_close()
    assert received == [{"text": "SQL Agent on db1\nPROBLEM a: failed, x\nSOLVED b: stale"}]
    with pytest.raises(ValueError):
        notify.send("file:///etc/passwd", "x")


def test_prometheus_escapes_labels():
    out = render("prometheus", "db", NOW, [Job('a "b"', runs=[run(1)])], [Problem('a "b"', "slow", "")])
    assert 'mssql_job_problem{job="a \\"b\\"",kind="slow"} 1' in out
    assert 'mssql_job_last_success_age_seconds{job="a \\"b\\""} 3600' in out
