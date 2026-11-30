"""Bounded offline v6 prefix/stream tests; no DB, sockets or provider calls."""

import io
import json
import os
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace as NS

import pytest
from agent_console import response_stream as stream
from agent_console.catalogue_multisource_protocol import PROTOCOL
from agent_console.draft_assistance import PreparedProviderRequest
from test_catalogue_multisource import build  # noqa: F401
from test_structured_understanding_adapter import prepared  # noqa: F401


def contract():
    # Local lexer fixture; request binding is independently built from real v6.
    return dict(
        protocol=PROTOCOL,
        rootKeys={
            "result",
            "candidateSuggestions",
            "sourceDecision",
            "candidateComparisons",
        },
        resultKeys={
            "kind",
            "intent",
            "relation",
            "answer",
            "clarificationQuestion",
            "understanding",
        },
        branches=tuple(
            dict(
                selectors=dict(
                    kind=frozenset([kind]),
                    intent=frozenset(intents),
                    relation=frozenset(relations),
                ),
                previewFields=frozenset(fields),
            )
            for kind, intents, relations, fields in [
                ("DIRECT_ANSWER", ["ANSWER"], ["INDEPENDENT"], ["answer"]),
                (
                    "NEEDS_CLARIFICATION",
                    ["ANSWER", "TASK"],
                    ["INDEPENDENT", "AMBIGUOUS"],
                    ["clarificationQuestion"],
                ),
                ("DRAFT_READY", ["TASK"], ["INDEPENDENT"], []),
            ]
        ),
    )


def test_exact_path_order_and_scalar_prefix():
    c = contract()
    assert stream._business_fields('{"result":{"answer":"先保存', c) == (
        "answer",
        "先保存",
    )
    assert stream._business_fields(
        '{"result":{"answer":"先保存", "kind":"DIRECT_ANSWER","intent":"ANSWER"', c
    ) == ("answer", "先保存")
    prefix = '{"result":{"kind":"DIRECT_ANSWER","intent":"ANSWER","answer":"'
    assert stream._business_fields(prefix + "建议\\u660e", c) == ("answer", "建议明")
    assert stream._business_fields(prefix + "建议\\uD83D\\uDE", c) == ("answer", "建议")
    assert stream._business_fields(prefix + "建议\\uD83D\\uDE00", c) == (
        "answer",
        "建议😀",
    )
    assert stream._business_fields(
        '{"result":{"kind":"NEEDS_CLARIFICATION","intent":"TASK","clarificationQuestion":"你指哪份',
        c,
    ) == ("clarificationQuestion", "你指哪份")
    nested = (
        '{"result":{"understanding":{"answer":"INTERNAL","description":"SECRET"},'
        '"kind":"DIRECT_ANSWER","intent":"ANSWER","answer":"可读'
    )
    assert stream._business_fields(nested, c) == ("answer", "可读")


def test_invalid_prefixes_are_latched_and_never_revive():
    prefix = '{"result":{"kind":"DIRECT_ANSWER","intent":"ANSWER","answer":"'
    invalid = [
        prefix + '正文","answer":"重复',
        prefix + '正文","kind":"DIRECT_ANSWER"',
        prefix + "正文\\q",
        prefix + "正文\\uGG",
        prefix + "正文\\uDC00",
        prefix + "正文\\uD83Dx",
        prefix + "正文\n",
        prefix + '正文",}',
        prefix + '正文"},"result":{}',
        prefix + '正文","understanding":{"x":1,"x":2}',
        prefix + '正文","understanding":-e',
        prefix + '正文","unknown":"x"',
        prefix + "x" * 6001,
        '{"result":{"answer":"x","kind":"DRAFT_READY"',
    ]
    for text in invalid:
        with pytest.raises(ValueError):
            stream._business_fields(text, contract())
        observer = stream._BusinessPreview(contract())
        observer.coordinate, observer.part = (0, "m"), True
        delta = dict(
            type="response.output_text.delta",
            output_index=0,
            item_id="m",
            content_index=0,
        )
        observer.event(delta, text)
        assert observer.snapshot["state"] == "CLEARED" and observer.invalid
        observer.event(delta, prefix + "不可复活")
        assert observer.snapshot["state"] == "CLEARED"


def test_only_prepared_v6_profile_gets_contract(build):  # noqa: F811
    actual = build()
    # Existing pure prepared fixture; no network and no runtime/model registration.
    compiled = stream.business_preview_contract(actual.request, actual.profile)
    assert compiled and compiled["protocol"] == PROTOCOL
    wrong = replace(actual.profile, adapter_revision="v5-catalogue-dialogue")
    assert stream.business_preview_contract(actual.request, wrong) is None
    payload = json.loads(actual.request.payload)
    payload["instructions"] = "not the prepared instructions"
    changed = PreparedProviderRequest(
        json.dumps(payload).encode(), actual.request.quote
    )
    assert stream.business_preview_contract(changed, actual.profile) is None


def events(parts, *, failure=False):
    values = [
        dict(
            type="response.output_item.added",
            output_index=0,
            item=dict(type="message", role="assistant", id="m"),
        ),
        dict(
            type="response.content_part.added",
            output_index=0,
            item_id="m",
            content_index=0,
            part=dict(type="output_text"),
        ),
    ]
    values += [
        dict(
            type="response.output_text.delta",
            output_index=0,
            item_id="m",
            content_index=0,
            delta=p,
        )
        for p in parts
    ]
    values.append(
        dict(type="response.incomplete")
        if failure
        else dict(
            type="response.completed", response={"status": "completed", "output": []}
        )
    )
    return values


def read(values, monkeypatch, observed, business=None):
    clock = iter(x / 5 for x in range(1000))
    monkeypatch.setattr(stream.time, "monotonic", lambda: next(clock))
    raw = b"".join(b"data: " + json.dumps(v).encode() + b"\n\n" for v in values)
    response = NS(
        status=200,
        getheader=lambda _: "text/event-stream",
        readline=io.BytesIO(raw).readline,
    )
    return stream.read_response(
        response,
        NS(maximum_response_bytes=200000, maximum_output_tokens=1000),
        observed.append,
        contract() if business is None else business,
    )


def test_two_business_prefixes_arrive_before_completed_and_completion_clears(
    monkeypatch, tmp_path
):
    parts = [
        '{"result":{"kind":"DIRECT_ANSWER","intent":"ANSWER","answer":"建议',
        "可供选择",
        ', 决定会确定行动。"}}',
    ]
    observed = []
    body = read(events(parts), monkeypatch, observed)
    drafts = [
        v["businessPreview"]["text"]
        for v in observed
        if v.get("businessPreview", {}).get("state") == "DRAFT"
    ]
    assert drafts[:2] == ["建议", "建议可供选择"]
    assert (
        observed[-1]["completed"] is True
        and observed[-1]["businessPreview"]["state"] == "CLEARED"
    )
    assert json.loads(body)["status"] == "completed"
    target = Path(
        os.environ.get("SAFE_STREAM_PROOF", str(tmp_path / "stream-proof.json"))
    )
    target.write_text(json.dumps(observed, ensure_ascii=False, indent=2))


def test_incomplete_and_bad_coordinates_never_become_final(monkeypatch):
    observed = []
    with pytest.raises(OSError):
        read(
            events(
                ['{"result":{"kind":"DIRECT_ANSWER","intent":"ANSWER","answer":"草稿'],
                failure=True,
            ),
            monkeypatch,
            observed,
        )
    assert observed[-1]["businessPreview"]["state"] == "CLEARED"
    observer = stream._BusinessPreview(contract())
    observer.event(
        dict(
            type="response.output_text.delta",
            output_index=0,
            item_id="not-a-message",
            content_index=0,
        ),
        '{"result":{"answer":"private',
    )
    assert observer.invalid and observer.snapshot["state"] == "CLEARED"
    observer = stream._BusinessPreview(contract())
    for e in events([])[:2]:
        observer.event(e, "")
    observer.event(
        dict(
            type="response.output_item.added",
            output_index=1,
            item=dict(type="message", role="assistant", id="m2"),
        ),
        "",
    )
    assert observer.invalid


def test_metrics_and_stage_clear_contract_is_not_a_text_sink():
    import ast

    from agent_console import responses_deadline

    tree = ast.parse(Path(responses_deadline.__file__).read_text())
    metric = next(
        n.value
        for n in ast.walk(tree)
        if isinstance(n, ast.Assign)
        and any(isinstance(t, ast.Name) and t.id == "stream_metrics" for t in n.targets)
        and isinstance(n.value, ast.DictComp)
    )
    value = {
        "preview": "old nested text",
        "businessPreview": {"text": "draft"},
        "characters": 3,
    }
    actual = eval(
        compile(ast.Expression(metric), "<actual metrics projection>", "eval"),
        {"value": value},
    )
    assert actual == {"characters": 3}
    for event in [
        dict(type="response.output_item.added", item="bad"),
        dict(type="response.content_part.added", part="bad"),
    ]:
        observer = stream._BusinessPreview(contract())
        observer.event(event, "")
        assert observer.invalid and observer.snapshot["state"] == "CLEARED"


def test_actual_sse_delivery_two_drafts_before_result(tmp_path):
    import asyncio
    import threading

    from agent_console.model_stream_api import model_response

    first, second = threading.Event(), threading.Event()
    values = events(
        [
            '{"result":{"kind":"DIRECT_ANSWER","intent":"ANSWER","answer":"建议',
            "可供选择",
            ', 决定确定行动。"}}',
        ]
    )
    lines = []
    ordinal = 0
    for value in values:
        if value["type"] == "response.output_text.delta":
            ordinal += 1
        gate = (
            first
            if ordinal == 2 and value["type"] == "response.output_text.delta"
            else second
            if value["type"] == "response.completed"
            else None
        )
        lines += [(b"data: " + json.dumps(value).encode() + b"\n", gate), (b"\n", None)]

    def readline(_limit):
        line, gate = lines.pop(0)
        if gate is not None and not gate.wait(3):
            raise RuntimeError("finite simulated delivery deadline")
        return line

    auth, frames, drafts = [], [], []

    def action():
        # Same catalogue filtering and parent invocation binding; no child process.
        def progress(v):
            stream.emit(
                {k: val for k, val in v.items() if k != "preview"}
                | {"invocationId": "controlled-invocation"}
            )

        stream.read_response(
            NS(status=200, getheader=lambda _: "text/event-stream", readline=readline),
            NS(maximum_response_bytes=200000, maximum_output_tokens=1000),
            progress,
            contract(),
        )
        return {
            "result": {
                "state": "SUCCEEDED",
                "resultKind": "DIRECT_ANSWER",
                "answer": "建议可供选择, 决定确定行动。",
            }
        }

    async def consume():
        response = await model_response(
            NS(headers={"accept": "text/event-stream"}), action, auth.append
        )
        async for frame in response.body_iterator:
            text = frame.decode() if isinstance(frame, bytes) else frame
            frames.append(text)
            if text.startswith("event: progress"):
                data = json.loads(text.split("data: ", 1)[1])
                preview = data.get("businessPreview") or {}
                if preview.get("state") == "DRAFT":
                    drafts.append(preview["text"])
                    if preview["text"] == "建议":
                        first.set()
                    if preview["text"] == "建议可供选择":
                        second.set()
        return frames

    try:
        asyncio.run(asyncio.wait_for(consume(), 4))
    finally:
        first.set()
        second.set()
    assert drafts[:2] == ["建议", "建议可供选择"]
    assert frames[-1].startswith("event: result")
    assert all(not f.startswith("event: result") for f in frames[:-1])
    assert auth[0] is None and auth.count("controlled-invocation") >= 2
    proof = dict(
        state="LOCAL_SSE_SIMULATION_NOT_MAIN",
        draftsBeforeFinalResult=drafts,
        finalEvent="result",
        progressAuthorizationChecks=auth,
        actualProvider=False,
        originalDecoderExercised=False,
        childProcessExercised=False,
    )
    target = Path(
        os.environ.get("SAFE_STREAM_PROOF", str(tmp_path / "stream-proof.json"))
    ).parent
    (target / "SSE_DELIVERY_PROOF.json").write_text(
        json.dumps(proof, ensure_ascii=False, indent=2)
    )
    (target / "SSE_REPLAY.txt").write_text("".join(frames))


def actual_contract(factory, **kwargs):
    actual = factory(**kwargs)
    value = stream.business_preview_contract(actual.request, actual.profile)
    assert value and value["branches"]
    return value


def prefix_observer(contract):
    observer = stream._BusinessPreview(contract)
    observer.coordinate, observer.part = (0, "m"), True
    event = dict(
        type="response.output_text.delta", output_index=0, item_id="m", content_index=0
    )
    return observer, event


def test_actual_initial_branches_reject_known_invalid_selectors(build):  # noqa: F811
    c = actual_contract(build)
    assert "protocol" not in c["resultKeys"]  # No invented model protocol marker.
    assert all("CURRENT_WORK" not in b["selectors"]["relation"] for b in c["branches"])
    for relation in ("AMBIGUOUS", "NOT_A_RELATION", "CURRENT_WORK"):
        text = (
            '{"result":{"relation":'
            + json.dumps(relation)
            + ',"kind":"DIRECT_ANSWER","intent":"ANSWER","answer":"建议保留选择'
        )
        observer, event = prefix_observer(c)
        observer.event(event, text)
        assert observer.invalid and observer.snapshot["state"] == "CLEARED"
    with pytest.raises(ValueError):
        stream._business_fields(
            '{"result":{"kind":"DIRECT_ANSWER","intent":"ANSWER",'
            '"answer":"x","relation":null',
            c,
        )
    for raw in ("null", "false", "{}", "[]"):
        text = (
            '{"result":{"relation":'
            + raw
            + ',"kind":"DIRECT_ANSWER","intent":"ANSWER","answer":"x'
        )
        with pytest.raises(ValueError):
            stream._business_fields(text, c)


def test_actual_prior_branches_allow_order_and_late_relation_then_clear(build):  # noqa: F811
    c = actual_contract(build, prior_text="Prior unstarted business goal")
    assert any(
        "CURRENT_UNSTARTED_GOAL" in b["selectors"]["relation"] for b in c["branches"]
    )
    # Completed kind/intent suffice while relation is still absent: real increment.
    early = (
        '{"result":{"answer":"建议保留选择","kind":"DIRECT_ANSWER","intent":"ANSWER"'
    )
    assert stream._business_fields(early, c) == ("answer", "建议保留选择")
    assert stream._business_fields(
        early + ',"relation":"CURRENT_UNSTARTED_GOAL"', c
    ) == ("answer", "建议保留选择")
    clarify = (
        '{"result":{"relation":"AMBIGUOUS","intent":"TASK",'
        '"kind":"NEEDS_CLARIFICATION","clarificationQuestion":"你指哪份'
    )
    assert stream._business_fields(clarify, c) == ("clarificationQuestion", "你指哪份")
    observer, event = prefix_observer(c)
    observer.event(event, early)
    assert observer.snapshot["state"] == "DRAFT"
    observer.event(event, early + ',"relation":"AMBIGUOUS"')
    assert observer.invalid and observer.snapshot["state"] == "CLEARED"
    observer.event(event, early + ',"relation":"INDEPENDENT"')
    assert observer.snapshot["state"] == "CLEARED"


def test_controlled_subset_of_real_compiled_branches_never_invents_answer(build):  # noqa: F811
    c = actual_contract(build)
    # Defensive projection-only narrowing, NOT a claim this altered payload is a
    # legal current server request: actual compiler always allows independent QA.
    narrowed = {
        **c,
        "branches": tuple(
            b for b in c["branches"] if "NEEDS_CLARIFICATION" in b["selectors"]["kind"]
        ),
    }
    direct = (
        '{"result":{"kind":"DIRECT_ANSWER","intent":"ANSWER","answer":"不能凭union放行'
    )
    with pytest.raises(ValueError):
        stream._business_fields(direct, narrowed)
    clarify = (
        '{"result":{"kind":"NEEDS_CLARIFICATION","intent":"TASK",'
        '"clarificationQuestion":"请说明哪份'
    )
    assert stream._business_fields(clarify, narrowed) == (
        "clarificationQuestion",
        "请说明哪份",
    )
    # The chosen branch must actually declare the target to be a string.
    no_string = {
        **narrowed,
        "branches": tuple(
            {**b, "previewFields": frozenset()} for b in narrowed["branches"]
        ),
    }
    with pytest.raises(ValueError):
        stream._business_fields(clarify, no_string)


@pytest.mark.parametrize("order", ["properties", "required"])
def test_actual_prepared_orders_show_partial_answer_before_late_tags(
    build,  # noqa: F811
    monkeypatch,
    tmp_path,
    order,
):
    import copy

    from agent_console.catalogue_multisource_wire import prepared_parts
    from test_catalogue_multisource import decoded

    actual = build(prior_text="Existing unstarted goal" if order == "required" else "")
    sent, _, _ = prepared_parts(actual.request.payload)
    schema = sent["text"]["format"]["schema"]
    branch = next(
        b
        for b in schema["properties"]["result"]["anyOf"]
        if b["properties"]["kind"]["enum"] == ["DIRECT_ANSWER"]
        and b["properties"]["relation"]["enum"] == ["INDEPENDENT"]
    )
    keys = list(branch["properties"]) if order == "properties" else branch["required"]
    root_keys = (
        list(schema["properties"]) if order == "properties" else schema["required"]
    )
    raw = copy.deepcopy(actual.result)
    raw["result"].update(
        kind="DIRECT_ANSWER",
        intent="ANSWER",
        relation="INDEPENDENT",
        understanding=[],
        title=None,
        description=None,
        clarificationQuestion=None,
        questions=[],
        dataNeeds=[],
        currentQuestionToken=None,
        questionAnswer=None,
        answer="建议可供选择, 决定确定行动。",
    )
    raw["candidateSuggestions"], raw["candidateComparisons"] = [], []
    raw["sourceDecision"].update(
        intent="NONE",
        token=None,
        evidence=[],
        metadataEvidence=[],
        selectionReason="",
        relevance="UNDETERMINED",
    )
    assert decoded(actual, raw)[0]["kind"] == "DIRECT_ANSWER"
    deltas, before_answer, after_answer, seen = [], [], [], False
    for key in keys:
        if key == "answer":
            seen = True
            continue
        target = after_answer if seen else before_answer
        target.append(
            json.dumps(key) + ":" + json.dumps(raw["result"][key], ensure_ascii=False)
        )
    leading, trailing, seen = [], [], False
    for key in root_keys:
        if key == "result":
            seen = True
            continue
        (trailing if seen else leading).append(
            json.dumps(key) + ":" + json.dumps(raw[key], ensure_ascii=False)
        )
    head = (
        "{"
        + (",".join(leading) + "," if leading else "")
        + '"result":{'
        + (",".join(before_answer) + "," if before_answer else "")
        + '"answer":"'
    )
    deltas = [
        head + "建议",
        "可供选择",
        ', 决定确定行动。"'
        + ("," + ",".join(after_answer) if after_answer else "")
        + "}"
        + ("," + ",".join(trailing) if trailing else "")
        + "}",
    ]
    # Exact original prepared schema order, not a favourable rearranged fixture.
    assert list(json.loads("".join(deltas))["result"]) == keys
    assert list(json.loads("".join(deltas))) == root_keys
    assert (
        decoded(actual, json.loads("".join(deltas)))[0]["answer"]
        == raw["result"]["answer"]
    )
    if order == "properties":
        assert all(
            json.dumps(k) + ":" not in head for k in ("kind", "intent", "relation")
        )
    else:
        assert (
            '"kind":' in head and '"intent":' not in head and '"relation":' not in head
        )
    observed = []
    c = stream.business_preview_contract(actual.request, actual.profile)
    read(events(deltas), monkeypatch, observed, c)
    drafts = [
        v["businessPreview"]["text"]
        for v in observed
        if v.get("businessPreview", {}).get("state") == "DRAFT"
    ]
    assert drafts[:2] == ["建议", "建议可供选择"]
    assert not any(v.get("completed") for v in observed[:-1])
    assert (
        observed[-1]["completed"]
        and observed[-1]["businessPreview"]["state"] == "CLEARED"
    )
    target = Path(os.environ.get("SAFE_FIELD_ORDER_PROOF", str(tmp_path)))
    target.mkdir(exist_ok=True)
    (target / ("field-first-" + order + ".json")).write_text(
        json.dumps(
            dict(
                state="LOCAL_PREPARED_ORDER_SIMULATION_NOT_PROVIDER",
                order=order,
                resultKeys=keys,
                rootKeys=root_keys,
                tagsBeforeFirstTwoDrafts=[
                    k
                    for k in ("kind", "intent", "relation")
                    if json.dumps(k) + ":" in head
                ],
                draftsBeforeFinal=drafts,
                finalOriginalDecoderPassed=True,
                realProvider=False,
                main=False,
            ),
            ensure_ascii=False,
            indent=2,
        )
    )


def test_field_first_late_selector_conflicts_and_exclusive_strings_never_revive(build):  # noqa: F811
    c = actual_contract(build)
    prefix = '{"result":{"answer":"建议保留选择"'
    conflicts = [
        ',"kind":"NEEDS_CLARIFICATION"',
        ',"intent":"TASK"',
        ',"relation":"AMBIGUOUS"',
        ',"clarificationQuestion":"另一种字段',
    ]
    for suffix in conflicts:
        observer, event = prefix_observer(c)
        observer.event(event, prefix)
        assert observer.snapshot["state"] == "DRAFT"
        observer.event(event, prefix + suffix)
        assert observer.invalid and observer.snapshot["state"] == "CLEARED"
        observer.event(
            event,
            prefix
            + ',"kind":"DIRECT_ANSWER","intent":"ANSWER","relation":"INDEPENDENT"',
        )
        assert observer.snapshot["state"] == "CLEARED"
    observer, event = prefix_observer(c)
    observer.event(event, prefix)
    observer.event(
        event, '{"result":{"answer":null'
    )  # No resetting accumulated evidence.
    assert observer.invalid


def test_clarification_string_first_nulls_and_nested_paths(build):  # noqa: F811
    c = actual_contract(build)
    first = '{"result":{"answer":null,"clarificationQuestion":"你指'
    assert stream._business_fields(first, c) == ("clarificationQuestion", "你指")
    later = first + (
        '哪份材料","kind":"NEEDS_CLARIFICATION","intent":"TASK","relation":"AMBIGUOUS"'
    )
    assert stream._business_fields(later, c) == (
        "clarificationQuestion",
        "你指哪份材料",
    )
    for prefix in [
        '{"result":{"answer":null,"clarificationQuestion":null',
        '{"result":{"understanding":{"answer":"INTERNAL","clarificationQuestion":"SECRET"},"answer":null,"clarificationQuestion":null',
    ]:
        assert stream._business_fields(prefix, c) == (None, "")
        observer, event = prefix_observer(c)
        observer.event(event, prefix)
        assert not observer.invalid and observer.snapshot["state"] == "CLEARED"
    # Null is not string evidence; a compatible clarification may follow.
    assert stream._business_fields(
        '{"result":{"answer":null,"kind":"NEEDS_CLARIFICATION","intent":"TASK","clarificationQuestion":"请明确',
        c,
    ) == ("clarificationQuestion", "请明确")


def delivery_with_times(
    entries,
    monkeypatch,
    observed,
    business,
    before_read=None,
    eof_error=False,
    disconnect_sink=False,
):
    from collections import deque

    clock, lines = [1.0], deque()
    for value, when in entries:
        data = (
            value
            if isinstance(value, bytes)
            else b"data: " + json.dumps(value).encode()
        )
        lines.extend([(data + b"\n", when, value), (b"\n", when, None)])

    def readline(_limit):
        if not lines:
            if eof_error:
                raise OSError("CONTROLLED_READER_FAILURE")
            return b""
        line, when, value = lines.popleft()
        if before_read and value is not None:
            before_read(value)
        clock[0] = when
        return line

    def progress(value):
        if (
            disconnect_sink
            and value.get("businessPreview", {}).get("state") == "CLEARED"
            and any(
                x.get("businessPreview", {}).get("state") == "DRAFT" for x in observed
            )
        ):
            observed.append({"clearAttemptWithDisconnectedSink": True})
            raise RuntimeError("CONTROLLED_SINK_DISCONNECTED")
        observed.append(value)

    monkeypatch.setattr(stream.time, "monotonic", lambda: clock[0])
    return stream.read_response(
        NS(status=200, getheader=lambda _: "text/event-stream", readline=readline),
        NS(maximum_response_bytes=200000, maximum_output_tokens=1000),
        progress,
        business,
    )


def first_draft_entries():
    initial = events([])[:2]
    delta = dict(
        type="response.output_text.delta",
        output_index=0,
        item_id="m",
        content_index=0,
        delta='{"result":{"answer":"建议',
    )
    return [(initial[0], 1.0), (initial[1], 1.0), (delta, 1.0)]


@pytest.mark.parametrize("fault", ["second_message", "second_part"])
def test_metadata_clear_reaches_callback_without_later_delta(
    build,  # noqa: F811
    monkeypatch,
    tmp_path,
    fault,
):
    c = actual_contract(build)
    observed, checked = [], []
    if fault == "second_message":
        bad = dict(
            type="response.output_item.added",
            output_index=1,
            item=dict(type="message", role="assistant", id="m2"),
        )
    else:
        bad = dict(
            type="response.content_part.added",
            output_index=0,
            item_id="m",
            content_index=0,
            part=dict(type="output_text"),
        )
    completion = dict(
        type="response.completed", response={"status": "completed", "output": []}
    )

    def before(value):
        if isinstance(value, dict) and value.get("type") == "response.completed":
            # This check happens BEFORE read_response can see completion: the
            # metadata clear was delivered with no subsequent text delta.
            assert any(
                v.get("businessPreview", {}).get("state") == "DRAFT" for v in observed
            )
            assert observed[-1]["businessPreview"]["state"] == "CLEARED"
            assert observed[-1]["elapsedMs"] <= 11
            checked.append(True)

    body = delivery_with_times(
        [*first_draft_entries(), (bad, 1.01), (completion, 2.0)],
        monkeypatch,
        observed,
        c,
        before,
    )
    assert checked == [True] and json.loads(body)["status"] == "completed"
    target = Path(os.environ.get("SAFE_CLEAR_PROOF", str(tmp_path)))
    target.mkdir(exist_ok=True)
    (target / (fault + ".json")).write_text(
        json.dumps(
            dict(
                state="LOCAL_CALLBACK_SIMULATION_NOT_MAIN",
                fault=fault,
                clearObservedBeforeCompletionWithoutLaterDelta=True,
                clearWithinOldCadence=True,
                observed=observed,
            ),
            ensure_ascii=False,
            indent=2,
        )
    )


def test_foreign_delta_clears_inside_cadence_and_never_revives(
    build,  # noqa: F811
    monkeypatch,
    tmp_path,
):
    c = actual_contract(build)
    observed, checked = [], []
    foreign = dict(
        type="response.output_text.delta",
        output_index=1,
        item_id="foreign",
        content_index=0,
        delta="foreign",
    )
    following = dict(
        type="response.output_text.delta",
        output_index=0,
        item_id="m",
        content_index=0,
        delta="FOLLOWING",
    )
    complete = dict(
        type="response.completed", response={"status": "completed", "output": []}
    )

    def before(value):
        if isinstance(value, dict) and value.get("delta") == "FOLLOWING":
            assert observed[-1]["businessPreview"]["state"] == "CLEARED"
            assert observed[-1]["elapsedMs"] <= 11
            checked.append(True)

    delivery_with_times(
        [*first_draft_entries(), (foreign, 1.01), (following, 1.02), (complete, 2.0)],
        monkeypatch,
        observed,
        c,
        before,
    )
    states = [v["businessPreview"]["state"] for v in observed if "businessPreview" in v]
    first_draft = states.index("DRAFT")
    assert states[first_draft + 1 :] and all(
        s == "CLEARED" for s in states[first_draft + 1 :]
    )
    assert checked == [True]
    target = Path(os.environ.get("SAFE_CLEAR_PROOF", str(tmp_path)))
    target.mkdir(exist_ok=True)
    (target / "foreign-delta.json").write_text(
        json.dumps(
            dict(
                state="LOCAL_CALLBACK_SIMULATION_NOT_MAIN",
                foreignClearBeforeNextDelta=True,
                permanentAfterForeignTextEntersGlobalBuffer=True,
                observed=observed,
            ),
            ensure_ascii=False,
            indent=2,
        )
    )


def test_terminal_and_exception_clear_preserve_original_result_or_failure(
    build,  # noqa: F811
    monkeypatch,
    tmp_path,
):
    c, results = actual_contract(build), []
    modes = [
        "completed",
        "bad_completion",
        "incomplete",
        "eof",
        "bad_json",
        "reader_error",
        "disconnected_sink",
    ]
    for mode in modes:
        observed, extra = [], []
        if mode in {"completed", "bad_completion"}:
            extra = [
                (
                    dict(
                        type="response.completed",
                        response={
                            "status": "completed" if mode == "completed" else "failed",
                            "output": [],
                        },
                    ),
                    1.01,
                )
            ]
        elif mode == "incomplete":
            extra = [(dict(type="response.incomplete"), 1.01)]
        elif mode == "bad_json":
            extra = [(b"data: {", 1.01)]
        if mode == "completed":
            body = delivery_with_times(
                first_draft_entries() + extra, monkeypatch, observed, c
            )
            assert json.loads(body) == {"status": "completed", "output": []}
            preserved = "completed-body-unchanged"
        else:
            with pytest.raises((OSError, json.JSONDecodeError)) as caught:
                delivery_with_times(
                    first_draft_entries() + extra,
                    monkeypatch,
                    observed,
                    c,
                    eof_error=mode == "reader_error",
                    disconnect_sink=mode == "disconnected_sink",
                )
            if mode == "bad_json":
                assert isinstance(caught.value, json.JSONDecodeError)
                preserved = "original-JSONDecodeError"
            else:
                expected = (
                    "CONTROLLED_READER_FAILURE"
                    if mode == "reader_error"
                    else "RESPONSE_STREAM_INVALID_COMPLETION"
                    if mode == "bad_completion"
                    else "RESPONSE_STREAM_INCOMPLETE"
                )
                assert str(caught.value) == expected
                preserved = expected
        if mode == "disconnected_sink":
            assert observed[-1].get("clearAttemptWithDisconnectedSink") is True
            received = False
        else:
            assert observed[-1]["businessPreview"]["state"] == "CLEARED"
            received = True
        results.append(
            dict(
                mode=mode,
                originalResultOrFailure=preserved,
                callbackClearReceived=received,
                disconnectedSinkDoesNotMaskOriginal=True,
            )
        )
    target = Path(os.environ.get("SAFE_CLEAR_PROOF", str(tmp_path)))
    target.mkdir(exist_ok=True)
    (target / "terminal-exception.json").write_text(
        json.dumps(
            dict(state="LOCAL_CALLBACK_SIMULATION_NOT_MAIN", results=results),
            ensure_ascii=False,
            indent=2,
        )
    )
