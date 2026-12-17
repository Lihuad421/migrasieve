"""Replay the same application probes against two branches of one SQLite snapshot."""

from __future__ import annotations

import json
import math
import sqlite3 as sql
from collections import Counter
from collections.abc import Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path
from time import monotonic
from typing import Any

Scalar = int | float | str | None
Params = list[Scalar] | dict[str, Scalar]
Cell = tuple[str, str]
Row = tuple[Cell, ...]
Report = dict[str, Any]
MAX_SOURCE_BYTES = 64 * 1024 * 1024


class Invalid(Exception):
    """An incomplete rehearsal must never count as success."""


@dataclass(frozen=True)
class Probe:
    name: str
    query: str
    params: Params
    mode: str
    write: str | None
    write_params: Params


@dataclass(frozen=True)
class Limits:
    rows: int = 10_000
    steps: int = 5_000_000
    show_values: bool = False

    def __post_init__(self) -> None:
        if self.rows < 1 or self.steps < 1000:
            raise Invalid("limits require at least 1 row and 1000 VM steps")


@dataclass
class Capture:
    columns: list[str]
    rows: list[Row]
    changes: int | None


def _unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise Invalid("duplicate JSON key")
        result[key] = value
    return result


def _params(value: Any) -> Params:
    if not isinstance(value, (list, dict)):
        raise Invalid("parameters must be a JSON array or object")
    for item in value.values() if isinstance(value, dict) else value:
        if item is None or isinstance(item, str):
            continue
        if type(item) is int and -(2**63) <= item < 2**63:
            continue
        if type(item) is float and math.isfinite(item):
            continue
        raise Invalid("use strings, null, signed 64-bit integers or finite real parameters")
    return value


def parse_contract(text: str) -> list[Probe]:
    try:
        doc = json.loads(text, object_pairs_hook=_unique)
    except (ValueError, RecursionError) as exc:
        raise Invalid("invalid contract JSON") from exc
    if not isinstance(doc, dict) or set(doc) != {"checks"}:
        raise Invalid("expected a JSON object with a checks array")
    if not isinstance(doc["checks"], list) or not 1 <= len(doc["checks"]) <= 100:
        raise Invalid("provide between 1 and 100 checks")
    fields = {"name", "query", "params", "mode", "write", "write_params"}
    names: set[str] = set()
    checks = []
    for i, obj in enumerate(doc["checks"], 1):
        if not isinstance(obj, dict) or set(obj) - fields:
            raise Invalid(f"check {i} has unknown fields or is not an object")
        for key in ("name", "query", "write"):
            if key == "write" and key not in obj:
                continue
            if not isinstance(obj.get(key), str) or not obj[key].strip():
                raise Invalid(f"check {i} needs a non-empty {key}")
        name = obj["name"].strip()
        if len(name) > 100 or not name.isprintable() or name in names:
            raise Invalid(f"check {i} needs a unique, printable name up to 100 characters")
        names.add(name)
        mode = obj.get("mode", "bag")
        if mode not in ("bag", "ordered", "columns"):
            raise Invalid(f"check {i} has an unknown mode")
        if "write_params" in obj and "write" not in obj:
            raise Invalid(f"check {i} has parameters without a write")
        checks.append(
            Probe(
                name,
                obj["query"],
                _params(obj.get("params", [])),
                mode,
                obj.get("write"),
                _params(obj.get("write_params", [])),
            )
        )
    return checks


def _memory() -> sql.Connection:
    db = sql.connect(":memory:", isolation_level=None, cached_statements=0)
    db.execute("PRAGMA foreign_keys = ON")
    db.execute("PRAGMA trusted_schema = OFF")
    db.execute("PRAGMA temp_store = MEMORY")
    db.setlimit(sql.SQLITE_LIMIT_ATTACHED, 0)
    db.setlimit(sql.SQLITE_LIMIT_LENGTH, 2 * 1024 * 1024)
    return db


def _clone(source: sql.Connection, target: sql.Connection) -> None:
    deadline = monotonic() + 8
    page_size = source.execute("PRAGMA page_size").fetchone()[0]

    def progress(status: int, left: int, total: int) -> None:
        if total * page_size > MAX_SOURCE_BYTES:
            raise Invalid("snapshot exceeds 64 MiB")
        if monotonic() > deadline:
            raise Invalid("snapshot timeout")

    source.backup(target, pages=128, progress=progress, sleep=0.05)
    target.execute(f"PRAGMA max_page_count = {MAX_SOURCE_BYTES // page_size}")


def snapshot(path: Path, target: sql.Connection) -> None:
    if not path.is_file() or not path.stat().st_size:
        raise Invalid("source must be an existing non-empty SQLite file")
    uri = path.resolve().as_uri() + "?mode=ro"
    with closing(sql.connect(uri, uri=True, timeout=1)) as source:
        source.execute("PRAGMA query_only = ON")
        _clone(source, target)


_READ = {sql.SQLITE_READ, sql.SQLITE_SELECT, sql.SQLITE_FUNCTION, sql.SQLITE_RECURSIVE}
_MUTATE = {sql.SQLITE_INSERT, sql.SQLITE_UPDATE, sql.SQLITE_DELETE}
_FORBIDDEN = {
    sql.SQLITE_ATTACH,
    sql.SQLITE_DETACH,
    sql.SQLITE_PRAGMA,
    sql.SQLITE_CREATE_VTABLE,
    sql.SQLITE_DROP_VTABLE,
}


@contextmanager
def _guard(db: sql.Connection, phase: str, limits: Limits) -> Iterator[None]:
    """Restrict operations by SQLite action code, independent of SQL spelling."""
    remaining = limits.steps
    denied = False
    mutated = False

    def tick() -> int:
        nonlocal remaining
        remaining -= 1000
        return int(remaining < 0)

    def authorize(
        code: int, first: str | None, second: str | None, schema: str | None, origin: str | None
    ) -> int:
        nonlocal denied, mutated
        if code in _MUTATE:
            mutated = True
        restricted_function = code == sql.SQLITE_FUNCTION and (second or "").lower() in {
            "load_extension",
            "readfile",
            "writefile",
            "fts3_tokenizer",
        }
        permitted = phase == "script" or code in _READ or (phase == "write" and code in _MUTATE)
        if (
            restricted_function
            or code in _FORBIDDEN
            or (schema and schema != "main")
            or not permitted
        ):
            denied = True
        return sql.SQLITE_DENY if denied else sql.SQLITE_OK

    db.set_progress_handler(tick, 1000)
    db.set_authorizer(authorize)
    try:
        yield
        if phase == "write" and not mutated:
            raise Invalid("write must perform a DML statement")
    except sql.Error as exc:
        if remaining < 0:
            raise Invalid("SQLite VM step budget exceeded") from exc
        if denied:
            raise Invalid(f"operation forbidden in {phase}") from exc
        raise
    finally:
        db.set_authorizer(None)
        db.set_progress_handler(None, 0)


def _script(db: sql.Connection, text: str, limits: Limits) -> None:
    with _guard(db, "script", limits):
        db.executescript(text)
    if db.in_transaction:
        raise Invalid("script leaves a transaction open")


def _cell(v: Any) -> Cell:
    if v is None:
        return "null", ""
    if isinstance(v, bytes):
        return "blob", v.hex()
    if isinstance(v, float):
        return "real", v.hex()
    if isinstance(v, int):
        return "integer", str(v)
    return "text", v


def _capture(db: sql.Connection, check: Probe, limits: Limits) -> Capture:
    changes = None
    if check.write is not None:
        start = db.total_changes
        with _guard(db, "write", limits):
            cursor = db.execute(check.write, check.write_params)
            if cursor.description is not None:
                raise Invalid("use a separate query instead of RETURNING")
        changes = db.total_changes - start
    with _guard(db, "read", limits):
        cursor = db.execute(check.query, check.params)
        if cursor.description is None:
            raise Invalid("query must return columns")
        columns = [col[0] for col in cursor.description]
        rows: list[Row] = []
        if check.mode != "columns":
            size = 0
            for row in cursor:
                if len(rows) >= limits.rows:
                    raise Invalid("row budget exceeded")
                typed = tuple(_cell(value) for value in row)
                size += sum(32 + len(v.encode("utf-8")) for _, v in typed)
                if size > 8 * 1024 * 1024:
                    raise Invalid("result exceeds 8 MiB budget")
                rows.append(typed)
    return Capture(columns, rows, changes)


def _run(db: sql.Connection, check: Probe, limits: Limits) -> Capture:
    if check.write is None:
        return _capture(db, check, limits)
    # A real commit in a disposable database catches deferred foreign keys.
    # Neither triggers nor connection-local state can leak to the next probe.
    with closing(_memory()) as scratch:
        _clone(db, scratch)
        return _capture(scratch, check, limits)


def _example(row: Row, show: bool) -> list[str]:
    return [f"{kind}:{value[:100]}" if show else kind for kind, value in row[:16]]


def _diff(before: Capture, after: Capture, mode: str, show: bool) -> Report:
    diff: Report = {}
    if before.columns != after.columns:
        diff["columns"] = [before.columns, after.columns]
    if before.changes != after.changes:
        diff["write_changes"] = [before.changes, after.changes]
    if mode == "bag":
        old, new = Counter(before.rows), Counter(after.rows)
        for key, delta in (("removed", old - new), ("added", new - old)):
            if delta:
                diff[key] = {"count": delta.total(), "example": _example(min(delta), show)}
    if mode == "ordered" and before.rows != after.rows:
        pos = next(
            (i for i, pair in enumerate(zip(before.rows, after.rows)) if pair[0] != pair[1]),
            min(len(before.rows), len(after.rows)),
        )
        diff["first_difference"] = {
            "row": pos + 1,
            "changed_columns": [
                i + 1 for i, (a, b) in enumerate(zip(before.rows[pos], after.rows[pos])) if a != b
            ]
            if pos < min(len(before.rows), len(after.rows))
            else [],
            "before": _example(before.rows[pos], show) if pos < len(before.rows) else None,
            "after": _example(after.rows[pos], show) if pos < len(after.rows) else None,
        }
    return diff


def _schema(db: sql.Connection) -> dict[str, str]:
    return {
        f"{kind} {name}": ddl
        for kind, name, ddl in db.execute(
            "SELECT type, name, sql FROM sqlite_schema WHERE name NOT GLOB 'sqlite_*'"
        )
    }


def _healthy(db: sql.Connection, limits: Limits) -> None:
    # Only internal, fixed PRAGMAs run outside the SQL policy.
    remaining = limits.steps

    def tick() -> int:
        nonlocal remaining
        remaining -= 1000
        return int(remaining < 0)

    db.set_progress_handler(tick, 1000)
    try:
        if db.execute("PRAGMA quick_check(1)").fetchone() != ("ok",):
            raise Invalid("integrity check failed")
        if db.execute("PRAGMA foreign_key_check").fetchone() is not None:
            raise Invalid("foreign key violation")
    finally:
        db.set_progress_handler(None, 0)


def _reason(exc: Exception, show: bool) -> str:
    if isinstance(exc, Invalid) or show:
        return str(exc)
    return getattr(exc, "sqlite_errorname", type(exc).__name__)


def rehearse(
    source: Path | None,
    migration: str,
    checks: list[Probe],
    limits: Limits = Limits(),
    *,
    seed: str | None = None,
) -> Report:
    """Return a deterministic, serializable report. Input errors have exit code 2."""
    report: Report = {
        "format": 1,
        "exit_code": 2,
        "values": "included" if limits.show_values else "hidden",
        "checks": [],
        "schema": {},
    }
    stage = "snapshot"
    try:
        if (source is None) == (seed is None) or not checks:
            raise Invalid("provide checks and exactly one input database or SQL seed")
        with closing(_memory()) as origin, closing(_memory()) as old, closing(_memory()) as new:
            if source is not None:
                snapshot(source, origin)
            elif seed is not None:
                origin.execute("PRAGMA max_page_count = 16384")
                _script(origin, seed, limits)
            _healthy(origin, limits)
            _clone(origin, old)
            stage = "migration"
            _script(origin, migration, limits)
            _healthy(origin, limits)
            _clone(origin, new)

            a, b = _schema(old), _schema(new)
            report["schema"] = {
                "added": sorted(b.keys() - a.keys()),
                "removed": sorted(a.keys() - b.keys()),
                "changed": sorted(k for k in a.keys() & b.keys() if a[k] != b[k]),
            }
            code = 0
            for check in checks:
                row: Report = {
                    "name": check.name,
                    "mode": check.mode,
                    "write": check.write is not None,
                    "diff": {},
                }
                report["checks"].append(row)
                stage = "baseline"
                try:
                    before = _run(old, check, limits)
                    stage = "candidate"
                    after = _run(new, check, limits)
                    row["diff"] = _diff(before, after, check.mode, limits.show_values)
                    if check.mode != "columns":
                        row["rows"] = [len(before.rows), len(after.rows)]
                    row["status"] = "changed" if row["diff"] else "same"
                    if row["diff"]:
                        code = max(code, 1)
                except (Invalid, sql.Error, ValueError, OverflowError) as exc:
                    # A failed baseline or an exhausted budget proves nothing.
                    incomplete = stage == "baseline" or not isinstance(exc, sql.Error)
                    if isinstance(exc, sql.Error) and getattr(exc, "sqlite_errorcode", 0) in {
                        sql.SQLITE_FULL,
                        sql.SQLITE_TOOBIG,
                        sql.SQLITE_NOMEM,
                        sql.SQLITE_INTERRUPT,
                    }:
                        incomplete = True
                    code = max(code, 2 if incomplete else 1)
                    row["status"] = "invalid" if incomplete else "broken"
                    row["diff"] = {stage: _reason(exc, limits.show_values)}
            report["exit_code"] = code
    except (Invalid, sql.Error, ValueError, OverflowError, OSError) as exc:
        report["error"] = {stage: _reason(exc, limits.show_values)}
    return report
