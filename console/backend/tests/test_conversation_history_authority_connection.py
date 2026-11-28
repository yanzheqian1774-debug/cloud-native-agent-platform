"""No sockets: actual owner adapters over a deterministic four-slot pool."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import UTC, datetime
from threading import Barrier, BoundedSemaphore, Lock
from types import SimpleNamespace

import pytest
from agent_console.authority_contracts import AuthorityError, ExactGrant
from agent_console.authority_postgres import PostgresAuthorityRepository
from agent_console.fixed_chat_grants import grants_on_connection
from agent_console.grant_administration_application import GenerationAuthorizationReader
from agent_console.read_access_recovery import current
from agent_console.resource_automation import bound_grants
from psycopg_pool import PoolTimeout


class Cursor:
    def fetchone(self):
        return None


class Connection:
    def execute(self, *_args, **_kwargs):
        return Cursor()

    @contextmanager
    def transaction(self):
        yield


class FourPool:
    def __init__(self):
        self.slots = BoundedSemaphore(4)
        self.mutex = Lock()
        self.entries = 0
        self.timeouts = 0

    @contextmanager
    def connection(self):
        if not self.slots.acquire(timeout=0.15):
            with self.mutex:
                self.timeouts += 1
            raise PoolTimeout("synthetic pool exhausted")
        with self.mutex:
            self.entries += 1
        try:
            yield Connection()
        finally:
            self.slots.release()


class Reader(GenerationAuthorizationReader):
    # Grant truth is synthetic; the real Generation revocation -> real repository
    # active_generation path is what forces the nested acquisition in this test.
    def has_current_grants(self, context, members, *, connection=None, **kwargs):
        if connection is None:
            with self.dynamic.connection_scope():
                pass
        return tuple(context.principal_id != "revoked" for _ in members)


def setup():
    repo = PostgresAuthorityRepository.__new__(PostgresAuthorityRepository)
    repo.pool = FourPool()
    generation = SimpleNamespace(generation=36)
    reader = Reader(generation, None, repo, recovery_epoch=0)
    service = SimpleNamespace(
        repository=repo,
        authorization=reader,
        generation=generation,
        recovery_epoch=0,
        clock=lambda: datetime.now(UTC),
    )
    return repo, service


def test_old_bound_repository_leaves_authorization_unbound_and_starves_four_slots():
    repo, service = setup()
    entered = Barrier(5)
    sampled = Barrier(5)

    def worker(i):
        with repo.connection_scope() as c:
            bound = bound_grants(service, c)
            assert bound.authorization is service.authorization
            entered.wait()
            result = current(
                bound,
                SimpleNamespace(principal_id=str(i)),
                (ExactGrant("PLAN", "READ", "plan:prepared:x"),),
            )
            sampled.wait()
            return result

    with ThreadPoolExecutor(max_workers=4) as threads:
        futures = [threads.submit(worker, i) for i in range(4)]
        entered.wait()
        with pytest.raises(
            AuthorityError, match="AUTHORITY_STORAGE_UNAVAILABLE"
        ) as failed:
            repo.touch_current_session(
                "synthetic",
                now=datetime.now(UTC),
                idle_expires_at=datetime.now(UTC),
                recovery_epoch=0,
            )
        assert isinstance(failed.value.__cause__, PoolTimeout)
        sampled.wait()
        assert [f.result() for f in futures] == ["UNAVAILABLE"] * 4
    assert repo.pool.entries == 4 and repo.pool.timeouts == 5


def test_same_connection_reader_avoids_nested_slots_and_keeps_context():
    repo, service = setup()
    entered = Barrier(4)
    seen = []

    def worker(i):
        with repo.connection_scope() as c:
            bound = grants_on_connection(service, c)
            entered.wait()
            assert (
                bound.repository is not repo
                and bound.authorization is not service.authorization
            )
            assert bound.authorization.connection is c
            value = current(
                bound,
                SimpleNamespace(principal_id="revoked" if i == 3 else str(i)),
                (ExactGrant("PLAN", "READ", "plan:prepared:x"),),
            )
            seen.append((i, c))
            return value

    with ThreadPoolExecutor(max_workers=4) as threads:
        result = list(threads.map(worker, range(4)))
    assert result == ["EFFECTIVE"] * 3 + ["NOT_EFFECTIVE"]
    assert repo.pool.entries == 4 and repo.pool.timeouts == 0
    assert len({id(c) for _, c in seen}) == 4
    assert (
        repo.touch_current_session(
            "synthetic",
            now=datetime.now(UTC),
            idle_expires_at=datetime.now(UTC),
            recovery_epoch=0,
        )
        is None
    )
    assert repo.pool.entries == 5


def test_history_prepare_binds_current_reads_and_takes_governance_before_local_locks(
    monkeypatch,
):
    from datetime import timedelta

    from agent_console import conversation_history_access as history
    from agent_console import conversation_work_history

    repo, grants = setup()
    order = []
    now = datetime.now(UTC)
    policy = SimpleNamespace(
        document=SimpleNamespace(historyReadEnabled=True, conversations=("conv",)),
        _require=lambda *_: (
            order.append("policy") or None,
            now,
            now + timedelta(hours=1),
        ),
    )
    service = SimpleNamespace(
        experience=policy, delegation=SimpleNamespace(grants=grants)
    )
    records = SimpleNamespace(
        owned=lambda *_args, **_kwargs: order.append("owned") or {"owner_id": "a"}
    )
    member = ExactGrant("PLAN", "READ", "plan:prepared:x")
    monkeypatch.setattr(
        history, "lock_owner_generation", lambda c: order.append("governance")
    )
    monkeypatch.setattr(history, "lock", lambda *_: order.append("local"))
    monkeypatch.setattr(history, "was_denied", lambda *_: False)
    monkeypatch.setattr(conversation_work_history, "targets", lambda *_: {member})
    original = history.grants_on_connection

    def same(service, c):
        result = original(service, c)
        assert result.authorization.connection is c
        return result

    monkeypatch.setattr(history, "grants_on_connection", same)
    with repo.connection_scope() as c:
        c.execute = lambda *_args, **_kwargs: SimpleNamespace(fetchall=lambda: [])
        # Real revocation read uses the bound repository and its active_generation.
        # No active generation means no dynamic revocation in this synthetic case.
        c.execute = lambda *_args, **_kwargs: SimpleNamespace(
            fetchall=lambda: [], fetchone=lambda: None
        )
        context = SimpleNamespace(
            principal_id="a", scope=SimpleNamespace(tenant_id="t", security_domain="s")
        )
        assert history.prepare(service, records, context, "conv", c) == {
            "available": True,
            "items": [{"state": "EFFECTIVE"}],
        }
    assert order == ["governance", "policy", "owned", "local"]
    assert repo.pool.entries == 1 and repo.pool.timeouts == 0
