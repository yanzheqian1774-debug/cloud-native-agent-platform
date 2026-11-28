"""Test-only failure metadata, before UUID teardown; no prompts or credentials."""

import hashlib
import json
import os
import re
import sys
from contextlib import suppress
from pathlib import Path

STAGES = {
    "STARTUP",
    "PREPARE",
    "CREDENTIAL",
    "CONNECT",
    "DNS",
    "TCP",
    "TLS",
    "SEND_REQUEST",
    "WAIT_HEADERS",
    "READ_BODY",
    "VALIDATE_RESPONSE",
    "CLOSE",
    "IPC",
}


def label(value):
    return (
        value
        if isinstance(value, str) and re.fullmatch(r"[A-Z_]{1,80}", value)
        else None
    )


def cleanup(value):
    if not isinstance(value, dict):
        return None
    result = {key: label(value.get(key)) for key in ("stage", "reason")}
    for key in (
        "worker_pid",
        "reaped",
        "kill_requested",
        "decision_seconds",
        "cleanup_seconds",
        "cancellation_checks",
        "cancellation_seconds",
    ):
        if type(value.get(key)) in (int, float, bool):
            result[key] = value[key]
    result["stage_seconds"] = (
        {
            key: seconds
            for key, seconds in value.get("stage_seconds", {}).items()
            if key in STAGES and type(seconds) in (int, float)
        }
        if isinstance(value.get("stage_seconds"), dict)
        else {}
    )
    return result


def tls_errors(server, destination):
    original = server.handle_error

    def observed(request, address):
        try:
            current = sys.exception()
            destination.append(type(current).__name__ if current else "UnknownError")
        except BaseException:
            pass
        return original(request, address)

    try:
        server.handle_error = observed
    except BaseException:
        return lambda: None

    def restore():
        with suppress(BaseException):
            server.handle_error = original

    return restore


def collect_metadata(e, service, request_count, thread_errors):
    result = {
        "schemaVersion": "catalogue-integration-failure-metadata.v1",
        "tlsRequests": request_count,
        "tlsThreadErrorTypes": list(thread_errors),
        "worker": cleanup(getattr(service.transport, "last_deadline", None)),
        "transportDispatchCount": getattr(service.transport, "dispatch_count", None),
        "sourceModules": {},
        "collectionErrorTypes": [],
    }
    for name in (
        "draft_assistance",
        "responses_deadline",
        "responses_jobs",
        "catalogue_dialogue_adapter",
        "catalogue_dialogue_runtime",
        "catalogue_selection_composition",
    ):
        try:
            module = sys.modules["agent_console." + name]
            path, cached = Path(module.__file__), Path(module.__cached__)
            result["sourceModules"][name] = {
                "path": str(path),
                "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                "size": path.stat().st_size,
                "mtimeNs": path.stat().st_mtime_ns,
                "cacheHeader": cached.read_bytes()[:16].hex()
                if cached.is_file()
                else None,
                "writeBytecodeDisabled": sys.dont_write_bytecode,
            }
        except BaseException as error:
            result["collectionErrorTypes"].append(type(error).__name__)
    try:
        with e.repo.connection_scope() as connection:
            connection.execute("SET LOCAL statement_timeout='1500ms'")
            rows = connection.execute(
                "SELECT DISTINCT ON(invocation_id) invocation_id,aggregate_version,"
                "record->>'state' AS state,record->>'reasonCode' AS reason,"
                "record->'localCleanup' AS cleanup FROM "
                "draft_assistance.invocation_versions ORDER BY "
                "invocation_id,aggregate_version DESC"
            ).fetchall()
            result["invocations"] = [
                {
                    "invocationId": row["invocation_id"],
                    "version": row["aggregate_version"],
                    "state": label(row["state"]),
                    "reason": label(row["reason"]),
                    "localCleanup": cleanup(row["cleanup"]),
                }
                for row in rows
            ]
            result["uuidDatabaseCounts"] = {
                name: connection.execute(
                    "SELECT count(*) AS n FROM " + table
                ).fetchone()["n"]
                for name, table in (
                    ("idempotencyClaims", "draft_assistance.idempotency_claims"),
                    ("reservations", "draft_provider_budget.reservations"),
                    ("settlements", "draft_provider_budget.settlements"),
                )
            }
    except BaseException as error:
        result["collectionErrorTypes"].append(type(error).__name__)
    return result


def write_report(path, value):
    path = Path(path)
    path.parent.mkdir(mode=0o700, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w") as stream:
        json.dump(value, stream, sort_keys=True, indent=2)
        stream.flush()
        os.fsync(stream.fileno())


def archive_failure(original, path, collect, *, write=write_report):
    """Never replace the failure, even when collection or filesystem is broken."""
    try:
        value = collect()
        value["failureType"] = type(original).__name__  # No exception message/body.
        write(path, value)
        original.add_note("Private failure metadata: " + str(path))
        return True
    except BaseException as error:
        try:
            original.add_note("Failure metadata unavailable: " + type(error).__name__)
            print(
                "Failure metadata unavailable: " + type(error).__name__, file=sys.stderr
            )
        except BaseException:
            pass
        return False
