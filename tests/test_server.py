"""Runs real jobs. Needs SQL Server with the Agent switched on; creates and deletes jobs named "jobwatch ..."."""
import json
import os
import time

import pytest

from jobwatch.cli import main

pytestmark = pytest.mark.skipif("MSSQL_PASSWORD" not in os.environ, reason="no SQL Server")

JOBS = {
    "jobwatch good": "SELECT 1",
    "jobwatch bad": "RAISERROR('file is missing', 16, 1)",
    "jobwatch long": "WAITFOR DELAY '00:00:40'",
}


def when_ready(cursor, sql, *args):
    """The Agent starts later than SQL Server and refuses commands until then."""
    import pymssql
    for attempt in range(60):
        try:
            return cursor.execute(sql, args)
        except pymssql.Error as error:
            # 14258: the Agent is starting, 22022: it is not running yet
            if attempt == 59 or not any(code in str(error) for code in ("14258", "22022")):
                raise
            time.sleep(0.5)


@pytest.fixture(scope="module")
def cursor():
    import pymssql
    with pymssql.connect(server=os.environ.get("MSSQL_HOST", "localhost"), user=os.environ.get("MSSQL_USER", "sa"),
                         password=os.environ["MSSQL_PASSWORD"], database="msdb", autocommit=True) as connection:
        with connection.cursor() as cur:
            for name, command in JOBS.items():
                when_ready(cur, "IF EXISTS (SELECT 1 FROM sysjobs WHERE name=%s) EXEC sp_delete_job @job_name=%s",
                           name, name)
                when_ready(cur, "EXEC sp_add_job @job_name=%s", name)
                when_ready(cur, "EXEC sp_add_jobstep @job_name=%s, @step_name='Load', @command=%s", name, command)
                when_ready(cur, "EXEC sp_add_jobserver @job_name=%s", name)
            yield cur
            for name in JOBS:
                cur.execute("EXEC sp_delete_job @job_name=%s", (name,))


def wait(cursor, sql, count=1):
    for _ in range(40):
        cursor.execute(sql)
        if cursor.fetchone()[0] >= count:
            return
        time.sleep(0.5)
    raise AssertionError(f"timed out: {sql}")


def outcomes(name):
    return ("SELECT COUNT(*) FROM sysjobhistory h JOIN sysjobs j ON j.job_id=h.job_id "
            f"WHERE h.step_id=0 AND j.name='{name}'")


def test_real_jobs(cursor, tmp_path, capsys):
    for name in JOBS:
        when_ready(cursor, "EXEC sp_start_job @job_name=%s", name)
    wait(cursor, outcomes("jobwatch good"))
    wait(cursor, outcomes("jobwatch bad"))
    wait(cursor, "SELECT COUNT(*) FROM sysjobactivity a JOIN sysjobs j ON j.job_id=a.job_id "
                 "WHERE j.name='jobwatch long' AND start_execution_date IS NOT NULL AND stop_execution_date IS NULL")
    # Give the long job a short past, as if it usually took one second.
    cursor.execute("""
        INSERT sysjobhistory (job_id, step_id, step_name, sql_message_id, sql_severity, message, run_status,
            run_date, run_time, run_duration, operator_id_emailed, operator_id_netsent, operator_id_paged,
            retries_attempted, server)
        SELECT TOP 3 (SELECT job_id FROM sysjobs WHERE name='jobwatch long'), 0, '(Job outcome)', 0, 0, '', 1,
            CONVERT(int, CONVERT(char(8), GETDATE() - 1, 112)), 0, 1, 0, 0, 0, 0, @@SERVERNAME
        FROM sys.all_objects""")
    config = tmp_path / "c.toml"
    config.write_text('ignore = ["sys*"]\n[defaults]\nslow_min_minutes = 0.02\n'
                      '[jobs."jobwatch good"]\nmax_age_hours = 1\n[jobs."jobwatch long"]\nmax_age_hours = 1\n')
    time.sleep(3)
    assert main(["--config", str(config), "--format", "json"]) == 1
    found = {(p["job"], p["kind"]): p["message"] for p in json.loads(capsys.readouterr().out)["problems"]}
    assert "step 1 (Load)" in found["jobwatch bad", "failed"] and "file is missing" in found["jobwatch bad", "failed"]
    assert "usually takes 1 s" in found["jobwatch long", "slow"]
    assert ("jobwatch long", "stale") in found  # its last success was yesterday
    assert not [k for k in found if k[0] == "jobwatch good"]


def test_read_only_login_is_enough(cursor, monkeypatch, capsys):
    cursor.execute("IF SUSER_ID('jobwatch_reader') IS NOT NULL DROP LOGIN jobwatch_reader")
    cursor.execute("CREATE LOGIN jobwatch_reader WITH PASSWORD = 'Local_test_456'")
    cursor.execute("CREATE USER jobwatch_reader FOR LOGIN jobwatch_reader")
    cursor.execute("ALTER ROLE db_datareader ADD MEMBER jobwatch_reader")
    try:
        monkeypatch.setenv("MSSQL_USER", "jobwatch_reader")
        monkeypatch.setenv("MSSQL_PASSWORD", "Local_test_456")
        assert main(["--format", "json"]) in (0, 1)
        assert json.loads(capsys.readouterr().out)["jobs"] >= len(JOBS)
    finally:
        cursor.execute("DROP USER jobwatch_reader")
        cursor.execute("ALTER LOGIN jobwatch_reader DISABLE")


def test_wrong_password_is_exit_code_2(monkeypatch, capsys):
    monkeypatch.setenv("MSSQL_PASSWORD", "wrong")
    assert main([]) == 2
    assert "Login failed" in capsys.readouterr().err
