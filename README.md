# mssql-jobwatch

[![tests](https://github.com/oneznamov/mssql-jobwatch/actions/workflows/ci.yml/badge.svg)](https://github.com/oneznamov/mssql-jobwatch/actions/workflows/ci.yml)

Finds SQL Server Agent jobs that failed, hang, or silently stopped running.

SQL Server can email you when a job fails. It says nothing when a job hangs for six hours, when somebody disabled it in March, or when its schedule was lost in a migration. mssql-jobwatch looks for those too. It is one command that only reads `msdb`, with nothing to install on the server.

Example output:

```console
$ mssql-jobwatch --config jobwatch.toml
db1: 42 jobs, 3 problems
  FAILED     Daily stock import
             2026-05-04 06:00, step 1 (Load): Cannot bulk load. The file "stock.csv" does not exist.
  SLOW       Rebuild indexes
             running for 6 h 12 min, usually takes 48 min
  STALE      Weekly sales import
             last success 19 days ago, expected every 170 h
```

## Install

```bash
pip install git+https://github.com/oneznamov/mssql-jobwatch
```

Python 3.9 or later. Tested with SQL Server 2019 and 2022.

## Set up

Create a login that can only read `msdb`:

```sql
CREATE LOGIN jobwatch WITH PASSWORD = '...';
USE msdb;
CREATE USER jobwatch FOR LOGIN jobwatch;
ALTER ROLE db_datareader ADD MEMBER jobwatch;
```

```bash
export MSSQL_HOST=db1 MSSQL_USER=jobwatch MSSQL_PASSWORD='...'
mssql-jobwatch
```

## What it finds

| Problem | Meaning |
|---|---|
| `failed` | the last run failed; the message comes from the step that broke |
| `cancelled` | somebody stopped the last run |
| `slow` | running now, much longer than the median of its successful runs |
| `stale` | no success within `max_age_hours` |
| `disabled` | the config says how often the job must run, but it is switched off |

`failed`, `cancelled` and `slow` work without a config. `stale` and `disabled` need to know what you expect:

```toml
ignore = ["syspolicy_purge_history", "test *"]

[defaults]
slow_factor = 3
slow_min_minutes = 10

[jobs."Daily *"]
max_age_hours = 26
```

If a name in the config matches no job, you get a warning. Otherwise a renamed job would quietly stop being watched.

## Alerts

Run it every few minutes from cron or Task Scheduler:

```bash
export SLACK_WEBHOOK='https://hooks.slack.com/...'
mssql-jobwatch --config jobwatch.toml --webhook-env SLACK_WEBHOOK --state state.json
```

With `--state` only changes are sent: a new problem once, and a message when it is solved. If the webhook is down, the message is repeated next time. The address is read from a variable, so it does not show up in the process list.

For Prometheus, write `--format prometheus` to a file for the node_exporter textfile collector.

Exit codes: 0 no problems, 1 problems found, 2 the check itself failed.

## Limits

- Do not schedule it as an Agent job on the same server: if the Agent stops, so does the check.
- Agent history is limited by default to 100 rows per job. For jobs that run every minute, raise the limit in the Agent properties.
- Webhooks must accept `{"text": "..."}`, as Slack and Mattermost do.
- SQL logins only, no Windows authentication yet.

## License

MIT
