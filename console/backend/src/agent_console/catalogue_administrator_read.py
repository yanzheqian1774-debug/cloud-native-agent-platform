"""Current D12 viewer READ of immutable original catalogue evidence.

No caller identity is replaced. Originator fields are data from persisted
invocations, never credentials or a dispatch/adoption context.
"""

import copy
import json
from types import SimpleNamespace as NS

from .catalogue_invocation_provenance import KEY, VERSION
from .conversation_catalogue_input import dependency_digest, require
from .draft_assistance import DraftResponse, DraftScope
from .draft_assistance_api import _payload
from .draft_assistance_postgres import PostgresDraftAssistanceRepository
from .private_conversation import digest


def _record(value):
    """Pure original-record validation; grants are exclusively the viewer's."""
    data = (value.conversation_context or {}).get(KEY)
    require(isinstance(data, dict), "CATALOGUE_PROVENANCE_UNAVAILABLE")
    multisource = (
        data.get("version") == "catalogue-invocation-provenance.v3-multisource"
    )
    if multisource:
        from .catalogue_multisource_provenance import validate_record

        proof = validate_record(data, value)
        inputs = [*proof["priorInputs"], *data["candidates"]]
        require(value.input_source is None, "MULTISOURCE_PROVENANCE_INVALID")
        limit = 48
    elif data.get("version") == "catalogue-invocation-provenance.v2-dialogue":
        from .catalogue_dialogue_provenance import validate_record

        proof = validate_record(data, value)
        inputs = [*proof["priorInputs"], *data["candidates"]]
        require(value.input_source is None, "DIALOGUE_PROVENANCE_INVALID")
        limit = 24
    else:
        require(
            data.get("version") == VERSION
            and set(data)
            == {
                "version",
                "inputVersion",
                "frameDigest",
                "dependenciesDigest",
                "purposePolicyDigest",
                "binding",
                "status",
                "truncated",
                "candidates",
            }
            and data["inputVersion"] == "SERVER_AUTHORIZED_SOURCE_CANDIDATES_V1",
            "CATALOGUE_PROVENANCE_UNAVAILABLE",
        )
        bound = data["binding"]
        require(
            isinstance(bound, dict)
            and bound
            == {
                "actor": value.initiating_principal_id,
                "tenant": value.scope.namespace,
                "domain": value.scope.security_domain,
                "conversation": bound.get("conversation"),
                "message": bound.get("message"),
                "journalVersion": bound.get("journalVersion"),
            },
            "CATALOGUE_CONTEXT_CHANGED",
        )
        proof = None
        inputs = [
            *data["candidates"],
            *([value.input_source] if value.input_source else []),
        ]
        limit = 9
    require(
        isinstance(data["candidates"], list)
        and len(data["candidates"]) <= (16 if multisource else 8)
        and data["dependenciesDigest"] == dependency_digest(data["candidates"]),
        "CATALOGUE_PROVENANCE_UNAVAILABLE",
    )
    if value.state.value == "SUCCEEDED":
        route = value.conversation_route or {}
        require(
            route.get("candidateFrameDigest") == data["frameDigest"]
            and route.get("candidateDependenciesDigest") == data["dependenciesDigest"],
            "CATALOGUE_PROVENANCE_UNAVAILABLE",
        )
    unique = {
        (
            x["source"]["resource_id"],
            x["source"]["revision_id"],
            x["source"]["digest"],
            x["sourceContentDigest"],
            *((x["sourceSchema"],) if multisource else ()),
        ): x
        for x in inputs
    }
    require(len(unique) <= limit, "CATALOGUE_PROVENANCE_UNAVAILABLE")
    return data, proof, list(unique.values())


def _frame(data, proof, read):
    """Reconstruct only original exact versions with the original token algorithm."""
    from .conversation_capability import describe
    from .conversation_catalogue_input import project, validate_frame

    multisource = (
        data.get("version") == "catalogue-invocation-provenance.v3-multisource"
    )
    if multisource:
        from .catalogue_multisource_protocol import project, validate_frame
    elif proof is not None:
        from .catalogue_dialogue_protocol import project, validate_frame

    items = []
    for candidate in data["candidates"]:
        require(
            set(candidate) == {"source", "sourceContentDigest", "sourceSchema", "token"}
        )
        value = read(candidate)
        raw = value["originalContent"]
        item = {
            **{
                k: value[k]
                for k in ("source", "sourceContentDigest", "sourceSchema", "name")
            },
            "label": describe(raw, {"state": "UNVERIFIED", "operations": []})["label"],
            "periods": raw.get("periods", []),
            "documentTitles": [
                d["title"]
                for d in raw.get("documents", [])
                if isinstance(d, dict) and isinstance(d.get("title"), str)
            ],
            "synthetic": True,
        }
        if proof is not None:
            if isinstance(raw.get("title"), str):
                item["sourceTitle"] = raw["title"]
            if candidate["sourceSchema"] == "document-review-source.v1":
                item["documentMetadata"] = [
                    {k: d[k] for k in ("id", "title", "role", "scope") if k in d}
                    for d in raw.get("documents", [])
                    if isinstance(d, dict)
                ]
        items.append(item)
    shape = NS(
        maximum_candidates=16 if multisource else 8,
        maximum_frame_bytes=24000 if multisource else 12000,
        policy_digest=data["purposePolicyDigest"],
    )
    kwargs = (
        dict(
            scan_complete=data["complete"],
            authority_state=data["authorityState"],
            scope_basis=data["scopeBasis"],
            enumeration_coverage=data["enumerationCoverage"],
            truncation_reasons=data["truncationReasons"],
        )
        if multisource
        else {"complete": data["complete"]}
        if proof is not None
        else {}
    )
    frame = project(items, data["binding"], shape, status=data["status"], **kwargs)
    frame["truncated"] = data["truncated"]
    frame["frameDigest"] = digest(
        {k: v for k, v in frame.items() if k != "frameDigest"}
    )
    validate_frame(frame)
    require(
        frame["frameDigest"] == data["frameDigest"]
        and dependency_digest(frame["candidates"]) == data["dependenciesDigest"],
        "CATALOGUE_ORIGINAL_FRAME_UNAVAILABLE",
    )
    return frame


def _messages(c, scope, actor, proof):
    messages = []
    for mid in proof["userMessageIds"]:
        row = c.execute(
            "SELECT m.content,m.message_id,m.created_at "
            "FROM private_conversation.messages m "
            "WHERE m.tenant_id=%s AND m.security_domain=%s AND m.conversation_id=%s "
            "AND m.message_id=%s AND m.author_id=%s AND NOT EXISTS(SELECT 1 FROM "
            "private_conversation.message_facts f WHERE f.tenant_id=m.tenant_id AND "
            "f.security_domain=m.security_domain "
            "AND f.conversation_id=m.conversation_id "
            "AND f.message_id=m.message_id)",
            (*scope, proof["conversationId"], mid, actor),
        ).fetchone()
        require(
            row is not None
            and isinstance(row["content"], str)
            and 0 < len(row["content"]) <= 4000
            and row["created_at"] is not None
            and row["created_at"].tzinfo is not None,
            "DIALOGUE_ORIGINAL_CONTEXT_UNAVAILABLE",
        )
        messages.append(
            {
                "messageId": mid,
                "text": row["content"],
                "createdAt": row["created_at"].isoformat(),
            }
        )
    require(
        digest(messages) == proof["userMessagesDigest"]
        and digest(messages[-1]) == proof["userMessageDigest"],
        "DIALOGUE_ORIGINAL_CONTEXT_UNAVAILABLE",
    )
    return messages


def _fact(c, scope, conversation, value):
    from .catalogue_dialogue_context import FIELDS
    from .conversation_actions import reference

    rows = c.execute(
        "SELECT message_id,facts FROM private_conversation.message_facts WHERE "
        "tenant_id=%s AND security_domain=%s AND conversation_id=%s AND "
        "facts->>'assistantResponse'='true' AND "
        "facts#>>'{source,invocationId}'=%s LIMIT 2",
        (*scope, conversation, value.invocation_id),
    ).fetchall()
    require(len(rows) == 1, "DIALOGUE_HISTORY_PRIOR_CHANGED")
    row, actual = rows[0], _payload(DraftResponse(value))["result"]
    facts = row["facts"]
    saved = facts.get("response") or {}
    require(
        facts.get("source") == reference("DRAFT", actual)
        and facts.get("invokedBy") == value.initiating_principal_id
        and facts.get("state") == "SUCCEEDED"
        and facts.get("userMessageId")
        == (value.conversation_context or {}).get("messageId")
        and facts.get("assistantResponse") is True
        and isinstance(facts.get("requestKey"), str)
        and 0 < len(facts["requestKey"]) <= 128
        and not facts.get("fixedCycleQuestion")
        and not facts.get("fixedCycleFocus")
        and saved.get("resultKind") == actual.get("resultKind")
        and saved.get("conversationRoute") == actual.get("conversationRoute"),
        "DIALOGUE_HISTORY_PRIOR_CHANGED",
    )
    if actual.get("reasonCode") != "RESULT_CONTENT_NOT_RETAINED":
        require(
            all(saved.get(k) == actual.get(k) for k in FIELDS),
            "DIALOGUE_HISTORY_PRIOR_CHANGED",
        )
    return row, {
        **{k: copy.deepcopy(saved.get(k)) for k in FIELDS},
        "priorSourceInference": copy.deepcopy(saved.get("conversationRoute")),
    }


def _source_identity(item):
    """Token-free read_selected identity, local to one viewer owner transaction."""
    from .plan_suggestion_domain import ExactReference

    ref = ExactReference.model_validate(item["source"])
    return (
        ref.resource_id,
        ref.revision_id,
        ref.digest,
        item["sourceContentDigest"],
        item["sourceSchema"],
    )


def read_original(port, viewer, invocation):
    """READ-only entry: current D12 proof and all READs on the SAME actual viewer."""
    from .development_administrator import for_call
    from .draft_assistance_authorization import read_grant
    from .workbench_business_problem import OwnerPrincipal

    require(port is not None, "CONVERSATION_SOURCE_NOT_READABLE")
    scope = (viewer.scope.tenant_id, viewer.scope.security_domain)
    require(
        scope == (invocation.scope.namespace, invocation.scope.security_domain),
        "DRAFT_ASSISTANCE_NOT_FOUND",
    )

    def read(call):
        require(for_call(call), "DRAFT_ASSISTANCE_NOT_FOUND")
        c = call.connection
        principal = OwnerPrincipal(viewer.principal_id, *scope)
        cache, sources, active = {}, {}, set()

        def current(value):
            require(
                value.scope == DraftScope.from_context(viewer),
                "DRAFT_ASSISTANCE_NOT_FOUND",
            )
            grant = read_grant(value)
            call.authority.require(
                principal, grant.owner, grant.action, grant.exact_resource
            )
            persisted = PostgresDraftAssistanceRepository._latest(
                c, value.scope, value.invocation_id
            )
            require(persisted == value, "DIALOGUE_HISTORY_PRIOR_CHANGED")

        def source(item):
            from .conversation_source_input import read_selected

            # First exact READ pins current permissions in this transaction;
            # every frame/token is still reconstructed and verified below.
            key = _source_identity(item)
            if key not in sources:
                sources[key] = json.loads(
                    read_selected(
                        port.access.automation, call, item, frozen_binding=True
                    )
                )
            return sources[key]

        def check(value):
            if value.invocation_id in cache:
                return cache[value.invocation_id]
            require(
                value.invocation_id not in active and len(cache) + len(active) < 33,
                "DIALOGUE_HISTORY_CHAIN_INVALID",
            )
            active.add(value.invocation_id)
            current(value)
            data, proof, inputs = _record(value)
            conversation = data["binding"]["conversation"]
            row = port.access.records.owned(c, viewer, conversation)
            require(
                row["owner_id"] == value.initiating_principal_id,
                "DRAFT_ASSISTANCE_NOT_FOUND",
            )
            for item in inputs:
                source(item)
            frame = _frame(data, proof, source)
            from .conversation_relation_context import sealed_snapshot

            snapshot = sealed_snapshot(
                conversation,
                data["binding"]["message"],
                None,
                {
                    "goal": None,
                    "scope": None,
                    "stage": "INITIAL_UNDERSTANDING",
                    "currentQuestion": None,
                },
                **({"goal_id": proof["goalId"]} if proof is not None else {}),
            )
            if proof is not None:
                from .catalogue_dialogue_context import KEY as DIALOGUE_KEY
                from .catalogue_dialogue_context import DialogueContextReader

                messages = _messages(c, scope, value.initiating_principal_id, proof)
                priors = {}
                for ref in proof["priorDrafts"]:
                    prior = PostgresDraftAssistanceRepository._latest(
                        c, value.scope, ref["invocationId"]
                    )
                    require(
                        prior is not None
                        and prior.initiating_principal_id
                        == value.initiating_principal_id
                        and prior.state.value == "SUCCEEDED"
                        and all(
                            getattr(prior, attr) == ref[key]
                            for attr, key in (
                                ("aggregate_version", "aggregateVersion"),
                                ("context_id", "contextId"),
                                ("turn_id", "turnId"),
                                ("turn_version", "turnVersion"),
                                ("terminal_observation_id", "terminalObservationId"),
                                ("profile_revision_id", "profileRevisionId"),
                            )
                        ),
                        "DIALOGUE_HISTORY_PRIOR_CHANGED",
                    )
                    prior_inputs, prior_frame = check(prior)
                    fact, response = _fact(c, scope, conversation, prior)
                    require(
                        fact["message_id"] == ref["factMessageId"]
                        and digest(fact["facts"]) == ref["factDigest"]
                        and prior_frame["frameDigest"] == ref["frameDigest"],
                        "DIALOGUE_HISTORY_PRIOR_CHANGED",
                    )
                    priors[prior.invocation_id] = (prior, prior_inputs, response)
                if proof["prior"]:
                    prior, prior_inputs, response = priors[
                        proof["prior"]["invocationId"]
                    ]
                    inherited = (
                        (prior.conversation_context or {}).get(
                            "catalogueMultisourceContext"
                        )
                        or (prior.conversation_context or {}).get(DIALOGUE_KEY)
                        or {}
                    ).get("priorDrafts", [])
                    require(
                        [*inherited, proof["prior"]] == proof["priorDrafts"]
                        and prior_inputs == proof["priorInputs"],
                        "DIALOGUE_HISTORY_CHAIN_INVALID",
                    )
                    snapshot = DialogueContextReader.snapshot(
                        conversation, proof["messageId"], proof, messages, response
                    )
                else:
                    snapshot["input"]["messageTimeBasis"] = {
                        "createdAt": messages[-1]["createdAt"],
                        "kind": "ACTUAL_USER_MESSAGE_TIMESTAMP_NOT_SCHEDULE",
                    }
                snapshot["contextDigest"] = digest(
                    {
                        "snapshot": snapshot["contextDigest"],
                        "catalogue": frame["frameDigest"],
                        "dialogue": proof["dialogueDigest"],
                    }
                )
            else:
                snapshot["contextDigest"] = digest(
                    {
                        "snapshot": snapshot["contextDigest"],
                        "catalogue": frame["frameDigest"],
                    }
                )
            require(
                snapshot["contextDigest"]
                == value.conversation_context.get("contextDigest"),
                "CATALOGUE_CONTEXT_CHANGED",
            )
            active.remove(value.invocation_id)
            cache[value.invocation_id] = (inputs, frame)
            return cache[value.invocation_id]

        _, frame = check(invocation)
        from .catalogue_derived_read import public_frame

        result = public_frame(frame)
        if frame["kind"] == "SERVER_AUTHORIZED_SOURCE_CANDIDATES_V3_MULTISOURCE":
            from .catalogue_multisource_history import public_frame as multisource_frame

            return multisource_frame(
                NS(
                    frame=frame,
                    dialogue=invocation.conversation_context[KEY]["dialogue"],
                )
            )
        if frame["kind"] == "SERVER_AUTHORIZED_SOURCE_CANDIDATES_V2_DIALOGUE":
            proof = invocation.conversation_context[KEY]["dialogue"]
            result.update(
                observationVersion="catalogue-observation.v2-dialogue",
                protocol="catalogue-dialogue.v1",
                wireVersion="conversation-understanding-wire.v5-dialogue",
                complete=frame["complete"],
                dialogueDigest=proof["dialogueDigest"],
                inputMessageId=proof["messageId"],
                rootMessageId=proof["rootMessageId"],
            )
        return result

    return port.access.authorizer.execute(
        viewer,
        (read_grant(invocation),),
        operation="READ_CATALOGUE_ADMINISTRATOR_HISTORY",
        payload={},
        path={},
        query={},
        handler=read,
    )
