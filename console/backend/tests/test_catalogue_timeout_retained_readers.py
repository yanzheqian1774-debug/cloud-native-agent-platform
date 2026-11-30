"""Closed adapter/wire reader classification and zero-dispatch old-v6 handles."""

import hashlib
import json
from types import SimpleNamespace as NS

import pytest
from agent_console.catalogue_multisource_runtime import (
    RetainedCatalogueReader,
    RetainedMultisourceReadService,
    retained_version,
)
from agent_console.draft_assistance import DraftAssistanceError


def reference(
    tmp_path,
    revision="v6-catalogue-multisource",
    wire="conversation-understanding-wire.v6-multisource",
    timeout=60,
):
    runtime = tmp_path / "runtime.json"
    runtime.write_text(
        json.dumps(
            {
                "adapter": {"revision": revision},
                "outputSchemaVersion": wire,
                "totalTimeoutSeconds": timeout,
            }
        )
    )
    runtime.chmod(0o600)
    policy = tmp_path / "policy.json"
    policy.write_text("{}")
    policy.chmod(0o600)
    return RetainedCatalogueReader(
        runtimePath=runtime,
        runtimeSha256=hashlib.sha256(runtime.read_bytes()).hexdigest(),
        policyPath=policy,
        policySha256=hashlib.sha256(policy.read_bytes()).hexdigest(),
    )


@pytest.mark.parametrize("version", [5, 6])
def test_exact_historical_adapter_wire_pair(version, tmp_path):
    ref = reference(
        tmp_path,
        revision="v5-catalogue-dialogue"
        if version == 5
        else "v6-catalogue-multisource",
        wire="conversation-understanding-wire.v5-dialogue"
        if version == 5
        else "conversation-understanding-wire.v6-multisource",
    )
    assert retained_version(ref) == "v" + str(version)


@pytest.mark.parametrize("fault", ["revision", "wire", "timeout", "bytes"])
def test_unknown_changed_or_new_timeout_reader_is_not_an_old_reader(fault, tmp_path):
    args = {}
    if fault == "revision":
        args["revision"] = "unknown"
    elif fault == "wire":
        args["wire"] = "conversation-understanding-wire.v5-dialogue"
    elif fault == "timeout":
        args["timeout"] = 120
    ref = reference(tmp_path, **args)
    if fault == "bytes":
        ref.runtimePath.write_bytes(ref.runtimePath.read_bytes() + b" ")
    with pytest.raises(DraftAssistanceError):
        retained_version(ref)


def test_three_original_states_read_only_no_exchange_or_credentials():
    values = {
        "old-1": NS(state="SUCCEEDED"),
        "old-2": NS(state="SUCCEEDED"),
        "old-3": NS(state="OUTCOME_UNKNOWN", held=194188),
    }
    calls = []

    class Original:
        profile = NS(profile_revision_id="original-v6-60")
        transport = NS(exchange=lambda *a, **k: calls.append("exchange"))
        credentials = NS(resolve=lambda *a, **k: calls.append("credential"))

        def read(self, ctx, identity):
            return values[identity]

        def observe(self, *a, **k):
            calls.append("observe")

    service = RetainedMultisourceReadService(Original())
    for identity, value in values.items():
        assert service.read("actual-viewer", identity) is value
    for name in [
        "begin",
        "submit",
        "observe",
        "cancel",
        "reject",
        "prepare",
        "transport",
        "credentials",
        "budget",
        "unknown_new_method",
    ]:
        with pytest.raises(DraftAssistanceError):
            getattr(service, name)
    assert (
        calls == []
        and values["old-3"].state == "OUTCOME_UNKNOWN"
        and values["old-3"].held == 194188
    )


@pytest.mark.parametrize(
    "fault", [None, "missing", "wrong-sha", "wrong-path", "runtime-bytes"]
)
def test_timeout_requires_the_exact_original_v6_reader(tmp_path, fault):
    from agent_console.catalogue_multisource_runtime import require_timeout_reader
    from test_provider_budget_timeout_successor import timeout_case

    raw, _, _ = timeout_case(tmp_path)
    policy = tmp_path / "prior-policy.json"
    policy.write_text("{}")
    policy.chmod(0o600)
    fields = dict(
        runtimePath=raw["oldRuntime"]["path"],
        runtimeSha256=raw["oldRuntime"]["sha256"],
        policyPath=policy,
        policySha256=hashlib.sha256(policy.read_bytes()).hexdigest(),
    )
    if fault == "wrong-sha":
        fields["runtimeSha256"] = "0" * 64
    elif fault == "wrong-path":
        fields["runtimePath"] = raw["newRuntime"]["path"]
        fields["runtimeSha256"] = raw["newRuntime"]["sha256"]
    elif fault == "runtime-bytes":
        from pathlib import Path

        p = Path(fields["runtimePath"])
        p.write_bytes(p.read_bytes() + b" ")
    ref = RetainedCatalogueReader(**fields)
    readers = [] if fault == "missing" else [(ref, NS())]
    if fault:
        with pytest.raises(DraftAssistanceError):
            require_timeout_reader({"command": raw}, readers)
    else:
        require_timeout_reader({"command": raw}, readers)
