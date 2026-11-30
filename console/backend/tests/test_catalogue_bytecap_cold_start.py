# ruff: noqa: F401,F811,E501 -- Original real PostgreSQL fixture imports.
"""Actual 64KB owner record through normal whole-app cold composition."""

from copy import deepcopy

import pytest
from agent_console.draft_assistance import DraftAssistanceError
from catalogue_multisource_live_support import authority
from test_context_call_admission import env
from test_openai_responses_draft_adapter import mock_responses
from test_recovery_bound_understanding import setup
from test_test_subject_cold_start import (
    test_real_workbench_cold_start_subject_closure as cold_case,
)


@pytest.fixture(autouse=True)
def lazy_real_pools(monkeypatch):
    """The own PG has 40 slots: don't retain idle synthetic setup-owner connections.

    Real pool, max_size=4, all normal SQL/transactions and owner factories remain.
    This is test capacity isolation, not a production connection-pool change.
    """
    from psycopg_pool import ConnectionPool

    original = ConnectionPool.__init__

    def initialize(self, *args, **kwargs):
        kwargs["min_size"] = 0
        kwargs["max_idle"] = 0.1
        return original(self, *args, **kwargs)

    monkeypatch.setattr(ConnectionPool, "__init__", initialize)


def test_legacy_16kb_normal_whole_app(
    env, setup, mock_responses, tmp_path, monkeypatch, request
):
    cold_case(env, setup, mock_responses, tmp_path, monkeypatch, request)


def test_64kb_normal_whole_app_three_subjects(
    env, setup, mock_responses, tmp_path, monkeypatch, request
):
    import catalogue_budget_normal_support as support
    from agent_console import provider_budget_context_adoption as adoption
    from agent_console.test_subject_identity import TEST_SUBJECTS
    from budget_context_adoption_fixture import pin

    original_setup = support.setup_successor
    original_read = adoption.require_runtime_byte_transition
    seen = set()
    configured_seen = set()
    checked = False

    def bounded_setup(*args, **kwargs):
        return original_setup(
            *args,
            **{
                **kwargs,
                "source_model9": True,
                "byte_cap_transition": True,
                "authorization_digest": (
                    "c59064288262b1227c0280bf504d463d58f1146d85cedeb289694402c1f29a6c"
                ),
            },
        )

    def real_read(c, owner, **kwargs):
        nonlocal checked
        before = c.execute(
            "SELECT count(*) n FROM draft_provider_budget.extension_context_adoptions"
        ).fetchone()["n"]
        record = original_read(c, owner, **kwargs)
        assert kwargs["predecessor"].maximum_input_bytes == 16384
        assert kwargs["profile"].maximum_input_bytes == 65536
        seen.add(kwargs["subject"])
        if getattr(owner, "subject_basis_policy", None) is not None:
            configured_seen.add(kwargs["subject"])
        if not checked and getattr(owner, "subject_basis_policy", None) is not None:
            checked = True
            for fault in (
                {"subject": "human:unknown"},
                {"account": "account:unknown"},
                {"configuration": {**kwargs["configuration"], "model_target": "wrong"}},
            ):
                with pytest.raises(
                    DraftAssistanceError, match="SUBJECT_POLICY_CHANGED"
                ):
                    original_read(c, owner, **{**kwargs, **fault})
            selected = getattr(owner, "subject_basis_policy", None)
            # No configured delegation: another subject cannot borrow donor funding.
            if selected is not None:
                del owner.subject_basis_policy
            try:
                with pytest.raises(
                    DraftAssistanceError, match="COLD_BYTE_CAP_NOT_ADOPTED"
                ):
                    original_read(c, owner, **{**kwargs, "subject": "human:unknown"})
            finally:
                if selected is not None:
                    owner.subject_basis_policy = selected
            if selected is not None:
                from agent_console.model_policy_approval import PinnedFile

                policy = PinnedFile.model_validate(selected).read()
                for field, value, expected in (
                    ("configurationDigest", "0" * 64, "SUBJECT_POLICY_CHANGED"),
                    ("rootAuthorizationDigest", "0" * 64, "SUBJECT_DONOR_CHANGED"),
                ):
                    bad = deepcopy(policy)
                    bad[field] = value
                    owner.subject_basis_policy = pin(
                        tmp_path, "bad-" + field + ".json", bad
                    )
                    try:
                        with pytest.raises(DraftAssistanceError, match=expected):
                            original_read(c, owner, **kwargs)
                    finally:
                        owner.subject_basis_policy = selected
                bad = deepcopy(policy)
                bad["source"]["predecessor"]["commandId"] = "not-adopted"
                owner.subject_basis_policy = pin(tmp_path, "no-adoption.json", bad)
                try:
                    with pytest.raises(
                        DraftAssistanceError, match="COLD_BYTE_CAP_NOT_ADOPTED"
                    ):
                        original_read(c, owner, **kwargs)
                finally:
                    owner.subject_basis_policy = selected
        assert (
            c.execute(
                "SELECT count(*) n FROM draft_provider_budget.extension_context_adoptions"
            ).fetchone()["n"]
            == before
        )
        return record

    monkeypatch.setattr(support, "setup_successor", bounded_setup)
    monkeypatch.setattr(adoption, "require_runtime_byte_transition", real_read)
    cold_case(env, setup, mock_responses, tmp_path, monkeypatch, request)
    assert checked
    assert seen == set(TEST_SUBJECTS)
    assert configured_seen == set(TEST_SUBJECTS)
