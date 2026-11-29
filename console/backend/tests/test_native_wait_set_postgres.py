"""Actual old v7 wait survives an additive set, same Task/Run/question once."""

# ruff: noqa: F401,F811 -- Original isolated owner fixtures, not model acceptance.
from pathlib import Path

import pytest
from agent_console.native_wait_configuration import DurableWaitConfiguration
from agent_runtime.native_loop import digest
from native_wait_set_support import make_set
from test_conversation_experience_admission import pytestmark as pgmark
from test_native_typed_answer_chain import actual_root_budget, typed_scope, typed_source
from test_native_typed_answer_chain import (
    test_saved_typed_c1_answer_reaches_same_native_question_once as exercise,
)
from test_owned_business_consumer_chain import (
    adopted,
    cleanup_consumer_resources,
    env,
    ordinary,
    owned_created,
    owned_ready,
    routed,
    setup,
)

pytestmark = [
    pgmark,
    pytest.mark.parametrize("adopted", ["NEEDS_DATA"], indirect=True),
    pytest.mark.parametrize(
        "owned_ready",
        [
            dict(
                mode="SOURCE_SUCCESSOR",
                prepare_source=typed_source,
                configure_scope=typed_scope,
            )
        ],
        indirect=True,
    ),
]


def test_old_v7_wait_then_set_resumes_original_owners_once(
    owned_created, tmp_path, request, monkeypatch
):
    import native_wait_document_support as support

    compose = support.compose
    proof = []

    def observed(*args, **kwargs):
        live = compose(*args, **kwargs)
        config = live.runtime.durable_wait
        path, _, document = make_set(
            tmp_path / "old-v7-set",
            digest(live.runtime.config),
            config.maximumHumanWaitSeconds,
        )
        legacy_bytes = Path(document["legacy"]["path"]).read_bytes()
        live.runtime.durable_wait = DurableWaitConfiguration.load(
            document["legacy"]["path"], digest(live.runtime.config)
        )
        run_once = live.worker.run_once
        switched = False

        def run():
            nonlocal switched
            result = run_once()
            if result.state == "DRAIN_FOR_INPUT" and not switched:
                with live.runtime.pool.connection() as c:
                    before = c.execute(
                        "SELECT checkpoint_digest,record "
                        "FROM skill_invocation.native_wait_checkpoints"
                    ).fetchall()
                    assert len(before) == 1
                    assert before[0]["record"]["executor_revision"] == "7"
                live.runtime.durable_wait = DurableWaitConfiguration.load(
                    path, digest(live.runtime.config)
                )
                assert Path(document["legacy"]["path"]).read_bytes() == legacy_bytes
                with live.runtime.pool.connection() as c:
                    assert (
                        c.execute(
                            "SELECT checkpoint_digest,record "
                            "FROM skill_invocation.native_wait_checkpoints"
                        ).fetchall()
                        == before
                    )
                proof.append((live, before, document["legacy"]["sha256"]))
                switched = True
            return result

        live.worker.run_once = run
        return live

    monkeypatch.setattr(support, "compose", observed)
    # Retains the original same Question/Task/Run, one interpretation,
    # 6 unique model keys,4 artifacts,1 continuation and no replay assertions.
    exercise(owned_created, tmp_path, request, "CONFIRM")
    assert len(proof) == 1
    live, before, pin = proof[0]
    with owned_created.repo.connection_scope() as c:
        assert (
            c.execute(
                "SELECT checkpoint_digest,record "
                "FROM skill_invocation.native_wait_checkpoints"
            ).fetchall()
            == before
        )
    assert live.runtime.durable_wait.legacy_pin.sha256 == pin
    print("OLD_V7_WAIT_SET_ORIGINAL_TASK_RESUMED", pin)
