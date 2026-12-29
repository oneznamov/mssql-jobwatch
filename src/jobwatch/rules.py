"""Decides what counts as a problem. No database access here."""
from __future__ import annotations

import sys
from dataclasses import dataclass, field
from datetime import timedelta
from fnmatch import fnmatchcase
from statistics import median

from .source import CANCELLED, FAILED, SUCCEEDED

if sys.version_info >= (3, 11):
    import tomllib
else:
    import tomli as tomllib

DEFAULTS = {"slow_factor": 3, "slow_min_minutes": 10, "max_age_hours": None}


@dataclass
class Config:
    ignore: list = field(default_factory=list)
    defaults: dict = field(default_factory=lambda: dict(DEFAULTS))
    jobs: list = field(default_factory=list)  # (name pattern, options), later entries win

    def options(self, name):
        """Returns (options, True if a pattern names this job)."""
        result, named = dict(self.defaults), False
        for pattern, options in self.jobs:
            if fnmatchcase(name.lower(), pattern.lower()):
                result.update(options)
                named = True
        return result, named


@dataclass
class Problem:
    job: str
    kind: str
    message: str


def _check(options, where):
    for name, value in options.items():
        if name not in DEFAULTS:
            raise ValueError(f"{where}: unknown option {name}")
        if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
            raise ValueError(f"{where}.{name} must be a positive number")


def load_config(path) -> Config:
    with open(path, "rb") as f:
        raw = tomllib.load(f)
    unknown = set(raw) - {"ignore", "defaults", "jobs"}
    if unknown:
        raise ValueError(f"unknown section {', '.join(sorted(unknown))}")
    config = Config(ignore=raw.get("ignore", []), jobs=list(raw.get("jobs", {}).items()))
    if not isinstance(config.ignore, list):
        raise ValueError("ignore must be a list of job names")
    _check(raw.get("defaults", {}), "defaults")
    config.defaults.update(raw.get("defaults", {}))
    for pattern, options in config.jobs:
        _check(options, f"jobs.{pattern}")
    return config


def duration(seconds) -> str:
    minutes = int(seconds) // 60
    if minutes < 1:
        return f"{int(seconds)} s"
    if minutes < 60:
        return f"{minutes} min"
    if minutes < 48 * 60:
        return f"{minutes // 60} h {minutes % 60} min"
    return f"{minutes // 1440} days"


def find_problems(jobs, now, config, days) -> list:
    problems = []
    for job in jobs:
        if any(fnmatchcase(job.name.lower(), p.lower()) for p in config.ignore):
            continue
        options, named = config.options(job.name)
        max_age = options["max_age_hours"]
        if not job.enabled:
            # Disabled jobs are normal, unless somebody declared how often this one must run.
            if named and max_age:
                problems.append(Problem(job.name, "disabled", "the job is disabled but expected to run"))
            continue
        last = job.runs[-1] if job.runs else None
        if last and last.status == FAILED:
            reason = " ".join(last.message.split())
            problems.append(Problem(job.name, "failed", f"{last.started:%Y-%m-%d %H:%M}, {reason}"))
        elif last and last.status == CANCELLED:
            problems.append(Problem(job.name, "cancelled", f"last run was stopped, {last.started:%Y-%m-%d %H:%M}"))

        good = [r for r in job.runs if r.status == SUCCEEDED]
        if job.running_since and len(good) >= 3:
            usual = median(r.seconds for r in good)
            elapsed = (now - job.running_since).total_seconds()
            if elapsed > max(options["slow_min_minutes"] * 60, usual * options["slow_factor"]):
                problems.append(Problem(job.name, "slow",
                                        f"running for {duration(elapsed)}, usually takes {duration(usual)}"))
        if max_age and (named or job.scheduled):
            if not good:
                problems.append(Problem(job.name, "stale", f"no successful run in the last {days} days"))
            else:
                finished = good[-1].started + timedelta(seconds=good[-1].seconds)
                age = (now - finished).total_seconds()
                if age > max_age * 3600:
                    problems.append(Problem(job.name, "stale",
                                            f"last success {duration(age)} ago, expected every {max_age:g} h"))
    return problems


def unmatched(jobs, config) -> list:
    """Patterns that match no job: a renamed job would otherwise stop being watched silently."""
    return [p for p, _ in config.jobs if not any(fnmatchcase(j.name.lower(), p.lower()) for j in jobs)]
