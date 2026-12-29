"""Reads job state from msdb. Only SELECT statements are used."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta

FAILED, SUCCEEDED, RETRY, CANCELLED, RUNNING = range(5)


@dataclass
class Run:
    started: datetime
    seconds: int
    status: int
    message: str = ""


@dataclass
class Job:
    name: str
    enabled: bool = True
    scheduled: bool = True
    running_since: datetime | None = None
    runs: list = field(default_factory=list)  # finished runs, oldest first


JOBS = """
SELECT CONVERT(varchar(36), j.job_id), j.name, j.enabled,
       (SELECT COUNT(*) FROM msdb.dbo.sysjobschedules js
        JOIN msdb.dbo.sysschedules s ON s.schedule_id = js.schedule_id
        WHERE js.job_id = j.job_id AND s.enabled = 1)
FROM msdb.dbo.sysjobs j ORDER BY j.name"""

# Rows of older sessions stay "running" forever when the Agent was killed.
ACTIVITY = """
SELECT CONVERT(varchar(36), job_id), start_execution_date
FROM msdb.dbo.sysjobactivity
WHERE session_id = (SELECT MAX(session_id) FROM msdb.dbo.syssessions)
  AND start_execution_date IS NOT NULL AND stop_execution_date IS NULL"""

HISTORY = """
SELECT CONVERT(varchar(36), job_id), step_id, step_name, run_status, run_date, run_time, run_duration, message
FROM msdb.dbo.sysjobhistory
WHERE run_date >= CONVERT(int, CONVERT(char(8), DATEADD(day, -%d, GETDATE()), 112))
ORDER BY instance_id"""


def agent_datetime(run_date: int, run_time: int) -> datetime:
    """msdb stores 20260105 and 73005 for 2026-01-05 07:30:05."""
    return datetime.strptime(f"{run_date:08}{run_time:06}", "%Y%m%d%H%M%S")


def agent_seconds(run_duration: int) -> int:
    """msdb stores 12345 for 1 h 23 min 45 s; hours may exceed 99."""
    return run_duration // 10000 * 3600 + run_duration // 100 % 100 * 60 + run_duration % 100


def build(jobs, activity, history) -> list:
    result = {i: Job(name, bool(enabled), bool(schedules)) for i, name, enabled, schedules in jobs}
    for job_id, started in activity:
        if job_id in result:
            result[job_id].running_since = started
    errors = {}  # the job outcome row only says "the job failed"; the step row says why
    for job_id, step_id, step_name, status, run_date, run_time, duration, message in history:
        if job_id not in result:
            continue
        if step_id:
            if status == FAILED:
                errors[job_id] = f"step {step_id} ({step_name}): {message}"
            continue
        if status in (FAILED, SUCCEEDED, CANCELLED):
            detail = errors.get(job_id) or message if status == FAILED else message
            result[job_id].runs.append(Run(agent_datetime(run_date, run_time), agent_seconds(duration), status, detail))
        errors.pop(job_id, None)
    return list(result.values())


def fetch(connection, days: int):
    """Returns (server time, jobs). All times are local times of the server."""
    with connection.cursor() as cursor:
        def rows(sql):
            cursor.execute(sql)
            return cursor.fetchall()
        # Activity first: a job that ends in between is then missing from neither list.
        now, activity = rows("SELECT GETDATE()")[0][0], rows(ACTIVITY)
        jobs = build(rows(JOBS), activity, rows(HISTORY % int(days)))
    for job in jobs:
        if job.running_since and any(abs(r.started - job.running_since) < timedelta(seconds=2) for r in job.runs):
            job.running_since = None
    return now, jobs
