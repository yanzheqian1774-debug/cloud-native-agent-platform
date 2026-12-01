"""Bounded retirement of an already closed test fixture's PostgreSQL clients.

This helper never closes clients, changes the database or substitutes elapsed
waiting for zero: each caller retains its original zero assertion and DROP.
"""

import time
from threading import Event

_TIMEOUT_SECONDS = 5.0
_ALL_BACKENDS = (
    "SELECT pid,state,wait_event_type,wait_event FROM pg_stat_activity "
    "WHERE datname=%s ORDER BY pid"
)
_CLIENT_BACKENDS = (
    "SELECT pid,state,wait_event_type,wait_event FROM pg_stat_activity "
    "WHERE datname=%s AND backend_type='client backend' ORDER BY pid"
)


def await_closed_backends(connection, database, *, client_backends_only=False):
    """Observe the caller's original backend predicate for at most five seconds."""
    if type(client_backends_only) is not bool:
        raise ValueError("client_backends_only must be a bool")
    query = _CLIENT_BACKENDS if client_backends_only else _ALL_BACKENDS
    deadline = time.monotonic() + _TIMEOUT_SECONDS
    while True:
        connection.execute("SELECT pg_stat_clear_snapshot()")
        clients = connection.execute(query, (database,)).fetchall()
        if not clients:
            return
        remaining = deadline - time.monotonic()
        assert remaining > 0, (
            "database backends did not retire after owner close",
            clients,
        )
        Event().wait(min(0.005, remaining))
