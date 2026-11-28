"""Forced failures prove diagnostics run before cleanup and never mask failure."""

import json
import stat
from types import SimpleNamespace as NS

import pytest
from catalogue_failure_metadata import archive_failure, cleanup, tls_errors


def test_original_failure_saved_before_cleanup_without_secret_message(tmp_path):
    events = []
    original = AssertionError("secret prompt/answer/DSN must not be archived")
    path = tmp_path / "private-failure" / "failure.json"

    def collect():
        events.append("collect-before-cleanup")
        return {
            "worker": cleanup(
                {
                    "stage": "TLS",
                    "reason": "WORKER_FAILURE",
                    "worker_pid": 17,
                    "reaped": True,
                    "prompt": "forbidden",
                    "stage_seconds": {"TLS": 0.1, "raw-body": 2},
                }
            ),
            "uuidDatabaseCounts": {
                "idempotencyClaims": 1,
                "reservations": 1,
                "settlements": 0,
            },
        }

    with pytest.raises(AssertionError) as caught:
        try:
            raise original
        except BaseException as error:
            assert archive_failure(error, path, collect)
            events.append("archived")
            raise
        finally:
            events.append("cleanup")
    assert caught.value is original
    assert events == ["collect-before-cleanup", "archived", "cleanup"]
    value = json.loads(path.read_text())
    assert value["worker"]["stage"] == "TLS" and value["worker"]["reaped"] is True
    assert "secret" not in path.read_text() and "forbidden" not in path.read_text()
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700


def test_diagnostic_failure_preserves_original_and_tls_observer_rethrows_nothing(
    tmp_path,
):
    original = RuntimeError("original owner error")
    events = []

    def broken_write(path, value):
        raise OSError("do not archive this body")

    with pytest.raises(RuntimeError) as caught:
        try:
            raise original
        except BaseException as error:
            assert not archive_failure(
                error, tmp_path / "failure.json", lambda: {}, write=broken_write
            )
            raise
        finally:
            events.append("cleanup")
    assert caught.value is original and events == ["cleanup"]
    assert "OSError" in str(original.__notes__)
    assert not (tmp_path / "failure.json").exists()
    server = NS(
        handle_error=lambda request, address: events.append("original-tls-handler")
    )
    types = []
    restore = tls_errors(server, types)
    try:
        raise ValueError("private TLS body")
    except ValueError:
        server.handle_error(None, None)
    restore()
    assert types == ["ValueError"] and events[-1] == "original-tls-handler"
