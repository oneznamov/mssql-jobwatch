from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error

import pymssql

from . import __version__, notify
from .rules import Config, find_problems, load_config, unmatched
from .source import SUCCEEDED, fetch


def _days(value):
    number = int(value)
    if not 1 <= number <= 3650:
        raise argparse.ArgumentTypeError("must be between 1 and 3650")
    return number


def _parser():
    parser = argparse.ArgumentParser(
        prog="mssql-jobwatch",
        description="Find SQL Server Agent jobs that failed, hang or stopped running.",
        epilog="Connection: MSSQL_HOST, MSSQL_PORT, MSSQL_USER, MSSQL_PASSWORD. "
               "Exit code: 0 no problems, 1 problems found, 2 the check itself failed.")
    parser.add_argument("--version", action="version", version=f"mssql-jobwatch {__version__}")
    parser.add_argument("--config", help="TOML file with rules")
    parser.add_argument("--days", type=_days, default=30, help="how much history to read (default 30)")
    parser.add_argument("--format", choices=("text", "json", "prometheus"), default="text")
    parser.add_argument("--webhook-env", metavar="NAME", help="environment variable with a Slack-compatible webhook")
    parser.add_argument("--state", help="file that remembers reported problems, so that only changes are sent")
    return parser


def _label(text):
    return text.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


def render(form, server, now, jobs, problems):
    if form == "json":
        return json.dumps({"server": server, "checked_at": now.isoformat(timespec="seconds"), "jobs": len(jobs),
                           "problems": [vars(p) for p in problems]}, indent=2, ensure_ascii=False)
    if form == "prometheus":
        out = ["# HELP mssql_job_problem Problems found in SQL Server Agent jobs.", "# TYPE mssql_job_problem gauge"]
        out += [f'mssql_job_problem{{job="{_label(p.job)}",kind="{p.kind}"}} 1' for p in problems]
        out += ["# HELP mssql_job_last_success_age_seconds Time since the last successful run started.",
                "# TYPE mssql_job_last_success_age_seconds gauge"]
        for job in jobs:
            good = [r for r in job.runs if r.status == SUCCEEDED]
            if job.enabled and good:
                age = (now - good[-1].started).total_seconds()
                out.append(f'mssql_job_last_success_age_seconds{{job="{_label(job.name)}"}} {age:.0f}')
        return "\n".join(out)
    out = [f"{server}: {len(jobs)} jobs, {len(problems)} problems"]
    out += [f"  {p.kind.upper():10} {p.job}\n             {p.message}" for p in problems]
    return "\n".join(out)


def main(argv=None):
    parser = _parser()
    args = parser.parse_args(argv)
    webhook = os.environ.get(args.webhook_env) if args.webhook_env else None
    if args.webhook_env and not webhook:
        parser.error(f"environment variable {args.webhook_env} is empty")
    if args.state and not webhook:
        parser.error("--state works only with --webhook-env")
    if "MSSQL_PASSWORD" not in os.environ:
        parser.error("set MSSQL_PASSWORD")
    server = os.environ.get("MSSQL_HOST", "localhost")
    try:
        config = load_config(args.config) if args.config else Config()
        with pymssql.connect(server=server, port=os.environ.get("MSSQL_PORT", "1433"),
                             user=os.environ.get("MSSQL_USER", "sa"), password=os.environ["MSSQL_PASSWORD"],
                             database="msdb", login_timeout=15, timeout=60) as connection:
            now, jobs = fetch(connection, args.days)
        problems = find_problems(jobs, now, config, args.days)
        for pattern in unmatched(jobs, config):
            print(f"mssql-jobwatch: no job matches {pattern!r}", file=sys.stderr)
        print(render(args.format, server, now, jobs, problems))
        if webhook:
            state = notify.load_state(args.state) if args.state else {}
            new, solved = notify.changes(problems, state)
            if new or solved:
                notify.send(webhook, notify.text(server, new, solved))
            if args.state:  # only after a successful send, so a failed one is repeated next time
                notify.save_state(args.state, problems)
        return 1 if problems else 0
    except urllib.error.URLError as error:  # never print the address, it is a secret
        print(f"mssql-jobwatch: webhook failed: {error.reason}", file=sys.stderr)
    except (pymssql.Error, OSError, ValueError) as error:
        print(f"mssql-jobwatch: {error}", file=sys.stderr)
    return 2
