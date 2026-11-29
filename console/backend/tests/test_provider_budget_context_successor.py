"""Exact added-basis lineage, without renewing any previous invocation lease."""

import json
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from types import SimpleNamespace as NS

import pytest
from agent_console.draft_assistance import DraftAssistanceError
from agent_console.draft_provider_budget_postgres import _digest
from agent_console.provider_budget_context_adoption import (
    Adoption,
    parse_command,
    read_context,
)
from agent_console.provider_budget_context_successor import (
    SCHEMA_V2,
    AdoptionV2,
    validate_predecessor,
)
from pydantic import ValidationError
from test_provider_budget_context_adoption import Records, document, owner_for


def pin(home, name, value):
    path = home / name
    path.write_text(json.dumps(value))
    path.chmod(0o600)
    return dict(path=str(path), sha256=sha256(path.read_bytes()).hexdigest())


def successor(tmp_path):
    original, value = document(tmp_path)
    prior = Adoption.model_validate(original)
    prepared = datetime.now(UTC) - timedelta(seconds=10)
    record = dict(
        schemaVersion="provider-budget-context-adoption.v1",
        command=prior.model_dump(mode="json"),
        preparedAt=prepared.isoformat(),
        evidence=dict(
            runtimeProfileDigest=prior.newConfiguration.profile_digest,
            publicationDecisionDigest=prior.publicationDecisionDigest,
        ),
    )
    doc = {
        **original,
        "schemaVersion": "provider-budget-context-adoption-command.v2",
        "commandId": "v5-to-v6",
        "oldConfiguration": original["newConfiguration"],
        "newConfiguration": {
            **original["newConfiguration"],
            "configuration_digest": "4" * 64,
            "profile_revision_id": "v6",
            "profile_digest": "5" * 64,
            "model_target": "model:v6",
        },
        "oldRuntime": original["newRuntime"],
        "newRuntime": pin(tmp_path, "v6.json", {"future": "synthetic"}),
        "predecessor": {
            "commandId": prior.commandId,
            "recordDigest": _digest(record),
            "record": pin(tmp_path, "v5-receipt.json", record),
        },
    }
    found = dict(
        extension_id=value.extensionId,
        subject_id=prior.subjectId,
        authorization_digest=prior.authorizationDigest,
        configuration_digest=prior.basis().configurationDigest,
        record=record,
        digest=_digest(record),
        prepared_at=prepared,
        expires_at=prior.expiresAt,
    )
    return doc, value, found


class PriorRows:
    def __init__(self, found):
        self.found, self.calls, self.now = found, [], datetime.now(UTC)

    def execute(self, query, args=()):
        self.calls.append(query)
        assert query.startswith("SELECT")
        return NS(
            fetchone=lambda: (
                {"now": self.now} if "clock_timestamp" in query else self.found
            )
        )


def test_adopted_basis_does_not_require_old_call_lease(tmp_path):
    doc, ext, prior = successor(tmp_path)
    command = parse_command(doc)
    assert isinstance(command, AdoptionV2)
    c = PriorRows(prior)
    assert (
        validate_predecessor(
            c,
            owner_for(command),
            command,
            ext,
            dict(command_id="old-activation", digest="2" * 64),
        ).newConfiguration
        == command.oldConfiguration
    )
    assert any("FOR SHARE" in q for q in c.calls)
    assert all("context_call" not in q and "invocation" not in q for q in c.calls)


@pytest.mark.parametrize(
    "key,value",
    [
        ("calls", 101),
        ("cost_microusd", 10000001),
        ("input_tokens", 65537),
        ("output_tokens", 8193),
        ("ledger_id", "other"),
    ],
)
def test_successor_limits_stay_exact(tmp_path, key, value):
    doc, _, _ = successor(tmp_path)
    doc["newConfiguration"][key] = value
    with pytest.raises((ValueError, DraftAssistanceError)):
        AdoptionV2.model_validate(doc)


@pytest.mark.parametrize(
    "change",
    [
        "subject",
        "authorization",
        "record-digest",
        "receipt",
        "old-runtime",
        "old-configuration",
        "activation",
        "expiry",
        "missing",
        "row-index",
        "prepared-time",
        "canonical-record",
        "v2-parent",
        "cycle",
    ],
)
def test_exact_predecessor_fail_closed(tmp_path, change):
    doc, ext, found = successor(tmp_path)
    c = PriorRows(found)
    if change == "subject":
        doc["subjectId"] = "human:other"
    elif change == "authorization":
        doc["authorizationDigest"] = "f" * 64
    elif change == "record-digest":
        doc["predecessor"]["recordDigest"] = "0" * 64
    elif change == "receipt":
        doc["predecessor"]["record"]["sha256"] = "0" * 64
    elif change == "old-runtime":
        doc["oldRuntime"] = doc["newRuntime"]
    elif change == "old-configuration":
        doc["oldConfiguration"] = {
            **doc["oldConfiguration"],
            "profile_digest": "0" * 64,
        }
    elif change == "activation":
        doc["activationDigest"] = "0" * 64
    elif change == "expiry":
        doc["expiresAt"] = (ext.expiresAt - timedelta(seconds=1)).isoformat()
    elif change == "missing":
        c.found = None
    elif change == "row-index":
        found["subject_id"] = "human:other"
    elif change == "prepared-time":
        found["prepared_at"] -= timedelta(seconds=1)
    elif change == "canonical-record":
        found["record"]["preparedAt"] = datetime.now(UTC).isoformat()
    elif change == "v2-parent":
        found["record"]["schemaVersion"] = SCHEMA_V2
    else:
        doc["predecessor"]["commandId"] = doc["commandId"]
    command = AdoptionV2.model_validate(doc)
    with pytest.raises((ValueError, DraftAssistanceError)):
        validate_predecessor(
            c,
            owner_for(command),
            command,
            ext,
            dict(command_id="old-activation", digest="2" * 64),
        )


class SuccessorRows(Records):
    def __init__(self, owner, command, predecessor):
        super().__init__(owner, command)
        self.mapping["record"]["schemaVersion"] = SCHEMA_V2
        self.mapping["digest"] = _digest(self.mapping["record"])
        self.predecessor = predecessor

    def execute(self, query, args=()):
        if "extension_context_adoptions" in query and "command_id=%s" in query:
            self.calls.append(query)
            return NS(fetchone=lambda: self.predecessor)
        return super().execute(query, args)


@pytest.mark.parametrize(
    "change",
    ["none", "old-context", "wrong-codec", "wrong-subject", "expired-predecessor"],
)
def test_runtime_codec_and_no_retroactive_context(tmp_path, change):
    doc, ext, prior = successor(tmp_path)
    command = AdoptionV2.model_validate(doc)
    owner = owner_for(command)
    c = SuccessorRows(owner, command, prior)
    if change == "old-context":
        c.row["created_at"] = c.mapping["prepared_at"] - timedelta(seconds=1)
        assert read_context(c, owner, c.row, ext) is None
    elif change == "none":
        assert read_context(c, owner, c.row, ext)[
            "basis"
        ] == command.basis().model_dump(mode="json")
    else:
        if change == "wrong-codec":
            c.mapping["record"]["schemaVersion"] = "provider-budget-context-adoption.v1"
            c.mapping["digest"] = _digest(c.mapping["record"])
        elif change == "wrong-subject":
            c.row["subject_id"] = "human:other"
        else:
            prior["expires_at"] = c.now - timedelta(seconds=1)
        with pytest.raises(DraftAssistanceError):
            read_context(c, owner, c.row, ext)


@pytest.mark.parametrize("value", [None, [], ["schemaVersion"], "v2", 7])
def test_non_object_command_preserves_v1_validation_error(value):
    with pytest.raises(ValidationError) as original:
        Adoption.model_validate(value)
    with pytest.raises(ValidationError) as dispatched:
        parse_command(value)
    assert dispatched.value.errors() == original.value.errors()


def test_unknown_command_schema_preserves_v1_rejection(tmp_path):
    original, _ = document(tmp_path)
    original["schemaVersion"] = "provider-budget-context-adoption-command.v99"
    with pytest.raises(ValidationError) as expected:
        Adoption.model_validate(original)
    with pytest.raises(ValidationError) as actual:
        parse_command(original)
    assert actual.value.errors() == expected.value.errors()
