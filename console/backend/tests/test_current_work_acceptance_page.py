from types import SimpleNamespace as N

from agent_console import workbench_current_work_acceptance as module


def test_acceptance_reads_only_authorized_page_and_strips_package(monkeypatch):
    checked = []

    class Owner:
        def __init__(self, *args):
            pass

        def read(self, preparation):
            checked.append(preparation)
            return {
                "status": "UNAVAILABLE" if preparation == "p2" else "ACCEPTED",
                "package": {"private": "must not leak"},
                "event": {"actor": "other"},
            }

    monkeypatch.setattr(module, "PreparedDeliveryAcceptance", Owner)
    monkeypatch.setattr(module, "parse_preparation", lambda p: p)
    call = N(
        connection=None,
        authority=None,
        context=N(principal_id="human:a", scope=N(tenant_id="t", security_domain="d")),
    )
    rows = [{"workflow_run_id": f"r{i}", "preparation": f"p{i}"} for i in range(3)]
    page = {"items": [{"workflowRunId": "r1"}, {"workflowRunId": "r2"}]}
    result = module.acceptance_page(call, rows, page, enabled=True)
    assert checked == ["p1", "p2"]
    assert result["acceptanceCoverage"] == "CURRENT_PAGE_ONLY"
    assert result["items"] == [
        {"workflowRunId": "r1", "deliveryAcceptanceStatus": "ACCEPTED"},
        {"workflowRunId": "r2", "deliveryAcceptanceStatus": "UNAVAILABLE"},
    ]


def test_accepted_projection_never_allows_more_than_25_formal_reads():
    import pytest
    from agent_console.workbench_current_work_query import CurrentWorkQuery
    from pydantic import ValidationError

    with pytest.raises(ValidationError, match="CURRENT_WORK_ACCEPTANCE_PAGE_TOO_LARGE"):
        CurrentWorkQuery(projection="accepted", pageSize=26)
    assert CurrentWorkQuery(projection="summary", pageSize=100).pageSize == 100


def test_feature_off_reads_no_acceptance_schema_or_package(monkeypatch):
    def forbidden(*args):
        raise AssertionError("feature off must not construct an owner")

    monkeypatch.setattr(module, "PreparedDeliveryAcceptance", forbidden)
    page = {"items": [{"workflowRunId": "r1"}]}
    assert module.acceptance_page(None, [], page)["items"] == [
        {"workflowRunId": "r1", "deliveryAcceptanceStatus": "UNAVAILABLE"}
    ]
