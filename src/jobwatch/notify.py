"""Sends changes to a webhook and remembers what was already reported."""
from __future__ import annotations

import json
import os
import urllib.request
from pathlib import Path


def load_state(path) -> dict:
    path = Path(path)
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def save_state(path, problems):
    path = Path(path)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps({f"{p.job}\n{p.kind}": p.message for p in problems}, ensure_ascii=False),
                         encoding="utf-8")
    os.replace(temporary, path)


def changes(problems, state):
    """Returns (new problems, solved ones as (job, kind))."""
    current = {f"{p.job}\n{p.kind}" for p in problems}
    new = [p for p in problems if f"{p.job}\n{p.kind}" not in state]
    return new, [tuple(key.split("\n")) for key in state if key not in current]


def text(server, new, solved) -> str:
    lines = [f"SQL Agent on {server}"]
    lines += [f"PROBLEM {p.job}: {p.kind}, {p.message}" for p in new]
    lines += [f"SOLVED {job}: {kind}" for job, kind in solved]
    return "\n".join(lines)


def send(url, message):
    if not url.startswith(("https://", "http://")):
        raise ValueError("the webhook address must start with https:// or http://")
    request = urllib.request.Request(url, json.dumps({"text": message}).encode(), {"Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=15):
        pass
