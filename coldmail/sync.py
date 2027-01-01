"""One stop list for every tool that sends for the owner. Stops are only ever added. Any doubt raises, and then nothing is sent."""
from __future__ import annotations

import hashlib
import json
import os
import re
from datetime import timedelta
from pathlib import Path

from .config import ConfigError
from .db import event, get_state, iso, parse, set_state
from .people import ListError, block, export_blocked, read_entry, sync_dnc_files

NAME = re.compile(r"[a-z0-9][a-z0-9-]{0,40}")


def _digest(entries) -> str:
    return hashlib.sha256(json.dumps(entries).encode()).hexdigest()


def shared_path(folder, name) -> Path:
    if not NAME.fullmatch(name or ""):
        raise ConfigError("a sender name in stop_sync may hold only small letters, numbers and dashes")
    return Path(folder) / f"stops-{name}.json"


def read_shared(folder, name, now=None, max_age_hours=None) -> set[tuple[str, str]]:
    """One sender's list. Missing, damaged or too old is an error."""
    try:
        data = json.loads(shared_path(folder, name).read_text(encoding="utf-8"))
        entries, at = data["entries"], parse(data["updated_at"])
        if data["sha256"] != _digest(entries):
            raise ValueError
        if "instantly_at" in data:  # that tool also passes on stops from Instantly, so those must be fresh too
            at = min(at, parse(data["instantly_at"]))
        found = {read_entry(value) for value in entries}
    except (OSError, ValueError, KeyError, TypeError, AttributeError, ListError) as exc:
        raise ListError(f"the shared stop list of {name} is missing or damaged") from exc
    if max_age_hours is not None and not timedelta(minutes=-10) <= now - at <= timedelta(hours=max_age_hours):
        raise ListError(f"the shared stop list of {name} is older than {max_age_hours} hours")
    return found


def publish(folder, name, rows, now, **extra) -> int:
    """Add our stops to our own file. What is already in it stays, so a new computer can never empty it."""
    path = shared_path(folder, name)
    if not Path(folder).is_dir():
        raise ListError("the shared stop list folder cannot be opened")
    rows = set(rows) | (read_shared(folder, name) if path.exists() else set())
    entries = sorted(("@" + value if kind == "domain" else value) for kind, value in rows)
    temp = path.with_suffix(f".{os.getpid()}.tmp")
    with open(temp, "w", encoding="utf-8") as handle:
        os.chmod(temp, 0o600)
        json.dump({"name": name, "updated_at": iso(now), "sha256": _digest(entries), "entries": entries, **extra}, handle)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temp, path)
    return len(entries)


def blocked_rows(con):
    return {(r["kind"], r["value"]) for r in con.execute("SELECT kind, value FROM blocked")}


def add_blocks(con, now, rows, reason) -> int:
    fresh = set(rows) - blocked_rows(con)
    for kind, value in sorted(fresh):
        block(con, now, value, reason, kind)
    return len(fresh)


def folder_of(cfg) -> Path:
    path = Path(os.path.expanduser(cfg["stop_sync"]["folder"]))
    return path if path.is_absolute() else cfg.root / path


def config_problem(cfg) -> str | None:
    s = cfg["stop_sync"]
    shared = bool(s["folder"] and s["others"])
    if s["only_sender"] is True:
        return "stop_sync says this is the only sender, but it also names another one" if s["others"] or s["instantly"] else None
    if s["instantly"] not in ("", "api", "file"):
        return "stop_sync: instantly must be api, file or empty"
    if s["others"] and not s["folder"]:
        return "stop_sync names other senders but has no shared folder"
    if not shared and not s["instantly"]:
        return "stop_sync is not set up: name every other tool that sends for you, or set only_sender to true if there is none"
    return None


def sync_all(con, cfg, now, instantly=None) -> None:
    """Pull every stop in, then hand every stop out. Run right before each email and each export."""
    problem = config_problem(cfg)
    s = cfg["stop_sync"]
    sync_dnc_files(con, cfg, now)
    if problem:  # reading still works without it. blockers() refuses to send.
        set_state(con, "stops_synced", None)
        return
    folder = folder_of(cfg) if s["folder"] else None
    def share():
        extra = {"instantly_at": get_state(con, "instantly_synced" if s["instantly"] == "api" else "instantly_file_at", "1970-01-01T00:00:00Z")} if s["instantly"] else {}
        publish(folder, s["name"], blocked_rows(con), now, **extra)
    if folder:
        share()  # ours goes out first, so a broken list elsewhere never holds back our stops, and two tools never wait for each other
        for name in s["others"]:
            add_blocks(con, now, read_shared(folder, name, now, s["max_age_hours"]), "shared list")
    if s["instantly"] == "api":
        from . import instantly as api
        (instantly or api.sync)(con, cfg, now)
        set_state(con, "instantly_synced", iso(now))
    elif s["instantly"] == "file":
        at = get_state(con, "instantly_file_at")
        if not at or now - parse(at) > timedelta(hours=s["max_age_hours"]):
            raise ListError(f"stops from Instantly were not brought in during the last {s['max_age_hours']} hours. Use block-file --from-instantly")
    if folder:
        share()
    export_blocked(con, cfg.data_dir / "do-not-contact.csv")
    set_state(con, "stops_synced", iso(now))


def problems(con, cfg, now) -> list[str]:
    problem = config_problem(cfg)
    if problem:
        return [problem]
    at = get_state(con, "stops_synced")
    if not at:
        return ["the stop lists were never synced. Do one practice run first"]
    if now - parse(at) > timedelta(hours=cfg["stop_sync"]["max_age_hours"]):
        return [f"the stop lists were last synced at {at}. Do a practice run"]
    return []


def exchange(folder, name, others, now, max_age_hours=24, add=()) -> set[tuple[str, str]]:
    """For any other sending tool: hand in its stops, get everyone's back. An error means: do not send."""
    publish(folder, name, add, now)
    rows = read_shared(folder, name)
    for other in others:
        rows |= read_shared(folder, other, now, max_age_hours)
    return rows
