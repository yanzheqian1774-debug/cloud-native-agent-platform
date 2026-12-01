"""Actual Native loop with deterministic decision port; no real model/provider."""

import pytest
from agent_console.native_data_adapters import (
    ADAPTERS,
    capabilities,
    configured,
    resolve,
)
from agent_console.native_data_evidence import verified_report
from agent_console.native_data_skill import NativeDataSkillExecutor
from agent_console.sales_diagnostic_skill import NativeSalesTools
from agent_console.sales_evaluation import CHECKS, evaluate_sales
from agent_console.skill_executor import SkillExecutorFailure
from agent_runtime.native_loop import NativeLoop
from test_native_diagnostic_tools import REFERENCE, Journal
from test_sales_generalization import source


class Decisions:
    def __init__(self, value):
        self.library = NativeSalesTools(value, REFERENCE)
        self.called = []

    def authorize(self, kind, request):
        return True  # Synthetic port, not deployed authorization evidence.

    def decide(self, context, **kwargs):
        seen = {
            o["tool"]: o["output"]
            for o in context["observations"]
            if o["kind"] == "TOOL_RESULT"
        }
        if "inspect_source" not in seen:
            name, args = "inspect_source", {}
        elif "summarize_sales" not in seen:
            name, args = "summarize_sales", {}
        elif "inspect_rows" not in seen:
            name, args = (
                "inspect_rows",
                {"rowIds": seen["summarize_sales"]["requiredRowIds"]},
            )
        elif "build_report" not in seen:
            name, args = "build_report", {}
        else:
            report = seen["build_report"]
            return {
                "action": "FINISH",
                "answer": {
                    "reportDigest": report["reportDigest"],
                    "inspectedRowIds": report["requiredRowIds"],
                    "businessAcceptance": False,
                },
            }
        return {"action": "TOOL", "tool": name, "arguments": args}

    def invoke(self, tool, arguments, **kwargs):
        self.called.append(tool.name)
        return self.library.invoke(tool.name, arguments)

    def verify(self, context, answer):
        return self.library.verify(context, answer)


def evidence():
    value = source()
    ports = Decisions(value)
    loop = NativeLoop(ports.library.tools, ports, Journal()).run(
        "synthetic-sales-native",
        "Observe September regional net sales, August reference only",
        ["No FX or causal claims"],
        {},
    )
    adapter = resolve(capabilities("sales-diagnostic-source.v1")[0])
    executor = NativeDataSkillExecutor(adapter, lambda *_: loop)
    inputs = {
        "schemaVersion": "native-data-input.v1",
        "synthetic": True,
        "source": value,
        "sourceSnapshot": REFERENCE,
    }
    read = executor.invoke("synthetic-read", "READ_DATA", inputs, 1000).output
    report = executor.invoke(
        "synthetic-report",
        "RENDER_REPORT",
        {**inputs, "dependencies": {"read": read}},
        1000,
    ).output
    return report, executor, value, ports


def test_sales_loop_exact_rows_five_checks_and_currency_separation():
    output, executor, value, ports = evidence()
    report = verified_report(output, executor.revision, value, REFERENCE)
    assert report is not None
    assert ports.called == [
        "inspect_source",
        "summarize_sales",
        "inspect_rows",
        "build_report",
    ]
    assert report["periods"] == ["2026-08", "2026-09"]
    assert report["metric"] == "RECOGNIZED_NET_SALES_EXCLUDING_TAX"
    assert {r["currency"] for r in report["currencyComparisons"]} == {
        "CNY",
        "EUR",
        "JPY",
    }
    assert {r["value"] for r in report["dimensions"]["region"]} == {
        "North",
        "South",
        "Europe",
        "Japan",
    }
    assert {
        r["currency"]: r["netSales"]["current"] for r in report["currencyComparisons"]
    } == {"CNY": "800.00", "EUR": "120.00", "JPY": "100.00"}
    assert report["excludedRows"]
    assert all(
        evaluate_sales(check, value, report, REFERENCE)[0] == "SATISFIED"
        for check in CHECKS
    )
    assert (
        output["nativeLoop"]["trace"][-1]["verification"]["businessAcceptance"] is False
    )


@pytest.mark.parametrize(
    "field",
    [
        "rows",
        "row_value",
        "report",
        "finish",
        "unknown",
        "acceptance",
        "adapter",
        "source",
    ],
)
def test_tampered_or_incomplete_native_evidence_rejected(field):
    output, executor, value, _ = evidence()
    if field == "rows":
        output["nativeLoop"]["trace"] = [
            s
            for s in output["nativeLoop"]["trace"]
            if s.get("observation", {}).get("tool") != "inspect_rows"
        ]
    elif field == "row_value":
        row = next(
            s["observation"]["output"]["rows"][0]
            for s in output["nativeLoop"]["trace"]
            if s.get("observation", {}).get("tool") == "inspect_rows"
        )
        row["values"]["netSales"] = "0"
    elif field == "report":
        output["nativeReport"]["currencyComparisons"][0]["netSales"]["current"] = (
            "99999.00"
        )
    elif field == "finish":
        output["nativeLoop"]["trace"][-1]["verification"]["passed"] = False
    elif field == "unknown":
        output["nativeLoop"]["status"] = "OUTCOME_UNKNOWN"
    elif field == "acceptance":
        output["nativeLoop"]["answer"]["businessAcceptance"] = True
    elif field == "adapter":
        output["adapter"]["configurationDigest"] = "f" * 64
    else:
        output["sourceSnapshot"]["digest"] = "f" * 64
    assert verified_report(output, executor.revision, value, REFERENCE) is None


def test_exact_descriptor_and_runtime_default_off_no_deterministic_fallback():
    descriptor = capabilities("sales-diagnostic-source.v1")[0]
    assert configured({}) == ()
    assert configured({"nativeDataAdapters": [descriptor]}) == (ADAPTERS[2],)
    wrong = {**descriptor, "configurationDigest": "f" * 64}
    with pytest.raises(ValueError):
        resolve(wrong)
    value = source()
    executor = NativeDataSkillExecutor(ADAPTERS[2])
    inputs = {
        "schemaVersion": "native-data-input.v1",
        "synthetic": True,
        "source": value,
        "sourceSnapshot": REFERENCE,
    }
    read = executor.invoke("read", "READ_DATA", inputs, 1000).output
    with pytest.raises(SkillExecutorFailure, match="MODEL_NOT_CONFIGURED"):
        executor.invoke(
            "analyze", "ANALYZE_DATA", {**inputs, "dependencies": {"read": read}}, 1000
        )
    library = NativeSalesTools(value, REFERENCE)
    for args in (
        {"rowIds": []},
        {"rowIds": ["unknown"]},
        {"rowIds": [True]},
        {"rowIds": ["S01", "S01"]},
    ):
        with pytest.raises(ValueError):
            library.invoke("inspect_rows", args)
    with pytest.raises(ValueError):
        library.invoke("external_write", {})


def test_sales_resource_envelope_and_unknown_owner_boundary():
    from agent_console.native_data_resource_bundle import resource_content

    descriptor = capabilities("sales-diagnostic-source.v1")[0]
    adapter = resolve(descriptor)
    executor = NativeDataSkillExecutor(adapter)
    bundle = resource_content(source(), descriptor)
    assert {op["name"] for op in bundle["skill"]["operations"]} == set(
        adapter.operations
    )
    for operation in bundle["skill"]["operations"]:
        assert operation["executorId"] == executor.revision.executor_id
        assert (
            operation["executorConfigurationDigest"]
            == executor.revision.configuration_digest
        )
        assert operation["inputSchema"]["properties"]["schemaVersion"]["enum"] == [
            "native-data-input.v1"
        ]
        assert operation["outputSchema"]["properties"]["schemaVersion"]["enum"] == [
            "native-data-output.v1"
        ]
    value = source()
    inputs = {
        "schemaVersion": "native-data-input.v1",
        "synthetic": True,
        "source": value,
        "sourceSnapshot": REFERENCE,
    }
    read = executor.invoke("read", "READ_DATA", inputs, 1000).output
    unknown = NativeDataSkillExecutor(adapter, lambda *_: {"status": "OUTCOME_UNKNOWN"})
    with pytest.raises(SkillExecutorFailure) as caught:
        unknown.invoke(
            "unknown", "ANALYZE_DATA", {**inputs, "dependencies": {"read": read}}, 1000
        )
    assert caught.value.outcome_unknown is True
