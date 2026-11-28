"""Typed history retains original perimeter/auth and never gains execution."""

from types import SimpleNamespace as NS

import pytest
from agent_console import catalogue_business_work_reader as module
from agent_console.authority_contracts import AuthorityError
from agent_console.owned_business_work_reader import OwnedBusinessWorkReader


def setup_parent(monkeypatch, *, changed=False):
    authority, admission, selection = object(), object(), object()
    old_policy = NS(digest="a" * 64)
    old = NS(
        path="old-exact-path",
        authorization=authority,
        generation=7,
        recovery_epoch=3,
        policy=old_policy,
        environment={"PINNED": "same"},
    )
    calls = []

    def parent(self, path, authorization, generation, epoch, **kwargs):
        calls.append((path, authorization, generation, epoch, kwargs))
        self.path, self.authorization, self.generation, self.recovery_epoch = (
            path,
            authorization,
            generation,
            epoch,
        )
        self.environment = kwargs.get("environment")
        self.retained_read_only = kwargs.get("_retained_read_only", False)
        self.policy = (
            NS(digest="b" * 64) if changed and self.retained_read_only else old_policy
        )
        self.retained_history = (
            {} if self.retained_read_only else {old_policy.digest: old}
        )

    monkeypatch.setattr(OwnedBusinessWorkReader, "__init__", parent)
    return authority, admission, selection, old, calls


def test_exact_typed_retained_reader_and_legacy_fact_delegation(monkeypatch):
    authority, admission, selection, old, calls = setup_parent(monkeypatch)
    current = module.CatalogueBusinessWorkReader(
        "current",
        authority,
        7,
        3,
        catalogue_admission=admission,
        selection=selection,
        retained_history_paths=("old-exact-path",),
    )
    retained = current.retained_history[old.policy.digest]
    assert type(retained) is module.CatalogueBusinessWorkReader
    assert retained.retained_read_only and not retained.retained_history
    assert (
        retained.authorization is authority
        and retained.generation == 7
        and retained.recovery_epoch == 3
    )
    assert retained.catalogue_admission is admission and retained.selection is selection
    assert retained.policy is old.policy and retained.environment == old.environment
    assert calls[1][4]["_retained_read_only"] is True
    assert calls[0][4]["retained_history_paths"] == ("old-exact-path",)
    monkeypatch.setattr(
        module,
        "saved",
        lambda *args: {"record": {"schemaVersion": "owned-business-admission.v1"}},
    )
    seen = []
    monkeypatch.setattr(
        OwnedBusinessWorkReader,
        "work",
        lambda self, c, ctx, problem, **kw: seen.append((self, kw)) or "original-v1",
    )
    ctx = NS(scope=NS(tenant_id="t", security_domain="d"))
    connection = NS(
        execute=lambda *args: NS(fetchone=lambda: {"invocation_id": "original"})
    )
    assert (
        retained.work(connection, ctx, NS(resource_id="problem"), history=True)
        == "original-v1"
    )
    assert seen == [(retained, {"history": True})]


def test_retained_file_changed_after_original_validation_rejects(
    monkeypatch,
):
    authority, admission, selection, _, _ = setup_parent(monkeypatch, changed=True)
    with pytest.raises(AuthorityError, match="OWNED_BUSINESS_RETAINED_POLICY_CHANGED"):
        module.CatalogueBusinessWorkReader(
            "current",
            authority,
            7,
            3,
            catalogue_admission=admission,
            selection=selection,
        )


def test_first_turn_empty_prior_still_checks_each_exact_source(monkeypatch):
    from datetime import UTC, datetime

    from agent_console import (
        catalogue_derived_read,
        catalogue_dialogue_history,
        owned_business_admission,
    )
    from agent_console.catalogue_source_selection import DIALOGUE_REVISION

    source = {
        "source": {
            "resource_id": "knowledge:source",
            "revision_id": "revision:exact",
            "digest": "a" * 64,
        },
        "sourceContentDigest": "b" * 64,
        "sourceSchema": "document-review-source.v1",
    }
    monkeypatch.setattr(
        catalogue_derived_read, "dependencies", lambda *args: (None, [source])
    )
    monkeypatch.setattr(
        catalogue_dialogue_history, "load_prior_values", lambda *args: ()
    )
    owner = module.CatalogueBusinessWorkReader.__new__(
        module.CatalogueBusinessWorkReader
    )
    checked = []

    def reads(c, context, grants, now, **kwargs):
        assert grants, "Empty bundle must not reach history authorization owner"
        checked.append(grants)
        assert kwargs == {"history": True}

    owner._reads = reads
    monkeypatch.setattr(
        module,
        "read_published",
        lambda *args, **kwargs: ("actual exact content", "name"),
    )
    observed = []
    monkeypatch.setattr(
        owned_business_admission,
        "observed_source",
        lambda source, content: observed.append((source, content)),
    )
    context = NS(scope=NS(tenant_id="t", security_domain="d"))
    value = NS(snapshot=NS(adapter_revision=DIALOGUE_REVISION))
    owner.candidate_reads(object(), context, value, datetime.now(UTC), history=True)
    assert len(checked) == 1 and len(checked[0]) == 1
    assert checked[0][0].owner == "KNOWLEDGE"
    assert observed == [(source, "actual exact content")]
