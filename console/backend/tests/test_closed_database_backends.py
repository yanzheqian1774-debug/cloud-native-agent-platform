"""Unit contract of bounded retirement observation, without any database."""

from unittest.mock import Mock, patch

import pytest
from closed_database_backends import await_closed_backends


class Observations:
    def __init__(self, rows):
        self.rows = iter(rows)
        self.calls = []

    def execute(self, query, parameters=None):
        self.calls.append((query, parameters))
        if "pg_stat_activity" in query:
            return Mock(fetchall=Mock(return_value=next(self.rows)))
        return Mock()


def test_delayed_retirement_requires_observed_zero():
    connection = Observations([[(123, "idle", "Client", "ClientRead")], []])
    waiter = Mock()
    with (
        patch("closed_database_backends.time.monotonic", side_effect=[0.0, 0.1]),
        patch("closed_database_backends.Event", return_value=waiter),
    ):
        await_closed_backends(connection, "isolated-fixture")
    assert len(connection.calls) == 4
    assert (
        connection.calls[0][0]
        == connection.calls[2][0]
        == ("SELECT pg_stat_clear_snapshot()")
    )
    waiter.wait.assert_called_once_with(0.005)
    assert all(query.startswith("SELECT ") for query, _ in connection.calls)


def test_persistent_leak_fails_at_bound_without_closing_client():
    connection = Observations([[(456, "idle", "Client", "ClientRead")]])
    waiter = Mock()
    with (
        patch("closed_database_backends.time.monotonic", side_effect=[0.0, 5.01]),
        patch("closed_database_backends.Event", return_value=waiter),
        pytest.raises(AssertionError, match="did not retire") as error,
    ):
        await_closed_backends(connection, "isolated-fixture")
    assert error.value.args[0][1] == [(456, "idle", "Client", "ClientRead")]
    waiter.wait.assert_not_called()
    assert all(query.startswith("SELECT ") for query, _ in connection.calls)


def test_backend_predicate_is_fixed_and_only_boolean_selectable():
    for client_only in (True, False):
        connection = Observations([[]])
        with patch("closed_database_backends.time.monotonic", return_value=0.0):
            await_closed_backends(
                connection, "isolated-fixture", client_backends_only=client_only
            )
        query, parameters = connection.calls[1]
        assert ("backend_type='client backend'" in query) is client_only
        assert parameters == ("isolated-fixture",)
    connection = Observations([])
    with pytest.raises(ValueError, match="must be a bool"):
        await_closed_backends(
            connection, "isolated-fixture", client_backends_only="SQL"
        )
    assert not connection.calls
