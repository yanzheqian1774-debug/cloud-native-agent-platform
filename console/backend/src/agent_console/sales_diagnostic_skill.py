"""Read-only two-period sales observations over an exact bounded CSV snapshot."""

import re
from collections import defaultdict
from decimal import Decimal, InvalidOperation
from typing import ClassVar

from .plan_suggestion_domain import ExactReference
from .resource_use_domain import canonical_digest
from .skill_executor import SkillExecutorFailure, SkillExecutorResult
from .skill_invocation_domain import ExecutorRevision
from .tabular_snapshot import SnapshotInputError, verify_snapshot

FIELDS = (
    "rowId",
    "period",
    "region",
    "channel",
    "product",
    "currency",
    "kind",
    "status",
    "netSales",
    "cost",
)
METRIC = "RECOGNIZED_NET_SALES_EXCLUDING_TAX"
OPERATIONS = (
    "READ_DATA",
    "VALIDATE_DATA",
    "SUMMARIZE",
    "ANALYZE_DATA",
    "RENDER_REPORT",
)
CONFIG = {
    "schemaVersion": "sales-diagnostic-skill.v1",
    "metric": METRIC,
    "operations": list(OPERATIONS),
    "currency": "SEPARATE_NO_IMPLICIT_FX",
    "claim": "OBSERVATIONAL_NOT_CAUSAL",
    "maxRows": 10000,
}


def fail(code):
    raise SkillExecutorFailure(code, outcome_unknown=False)


def money(value):
    if not isinstance(value, str) or not re.fullmatch(
        r"-?\d{1,13}(?:\.\d{1,2})?", value
    ):
        raise ValueError
    number = Decimal(value)
    if (
        not number.is_finite()
        or abs(number) > Decimal("1000000000000")
        or number.as_tuple().exponent < -2
        or number.as_tuple().exponent > 12
    ):
        raise ValueError
    return number


def validate_source(source):
    if (
        not isinstance(source, dict)
        or source.get("schemaVersion") != "sales-diagnostic-source.v1"
        or source.get("synthetic") is not True
        or source.get("metric") != METRIC
    ):
        fail("SALES_EXACT_SYNTHETIC_SOURCE_REQUIRED")
    periods = source.get("periods")
    if (
        not isinstance(periods, list)
        or len(periods) != 2
        or not all(isinstance(p, str) and p.strip() for p in periods)
        or len(set(periods)) != 2
    ):
        fail("SALES_PERIOD_CONTRACT_INVALID")
    try:
        snapshot = verify_snapshot(source["snapshot"])
        if len(snapshot["rows"]) > 10000:
            raise ValueError
        seen = set()
        rows = []
        excluded = []
        for item in snapshot["rows"]:
            row = item["values"]
            if not all(isinstance(row.get(f), str) and row[f].strip() for f in FIELDS):
                raise ValueError
            if (
                row["rowId"] in seen
                or row["period"] not in periods
                or row["status"] not in {"POSTED", "CANCELLED"}
                or row["kind"] not in {"SALE", "RETURN"}
            ):
                raise ValueError
            seen.add(row["rowId"])
            if (
                len(row["currency"]) != 3
                or not row["currency"].isascii()
                or not row["currency"].isalpha()
                or not row["currency"].isupper()
            ):
                raise ValueError
            sales, cost = money(row["netSales"]), money(row["cost"])
            if (row["kind"] == "SALE" and (sales < 0 or cost < 0)) or (
                row["kind"] == "RETURN" and (sales > 0 or cost > 0)
            ):
                raise ValueError
            if row["status"] == "CANCELLED":
                excluded.append(
                    {
                        "rowId": row["rowId"],
                        "sourceLine": item["sourceLine"],
                        "reason": "CANCELLED",
                    }
                )
                continue
            rows.append(
                {
                    **row,
                    "sourceLine": item["sourceLine"],
                    "sales": sales,
                    "costAmount": cost,
                }
            )
        if not rows:
            fail("SALES_NO_POSTED_ROWS")
    except (
        KeyError,
        TypeError,
        ValueError,
        InvalidOperation,
        SnapshotInputError,
    ) as exc:
        raise SkillExecutorFailure(
            "SALES_SOURCE_ROWS_INVALID", outcome_unknown=False
        ) from exc
    return rows, excluded


def text(number):
    return format(number.quantize(Decimal("0.01")), "f")


def compare(before, after):
    return {
        "baseline": text(before),
        "current": text(after),
        "delta": text(after - before),
        "changeRate": None if before == 0 else str((after - before) / abs(before)),
        "rateReason": "BASELINE_ZERO" if before == 0 else None,
    }


def analyze_sales(source, source_reference):
    rows, excluded = validate_source(source)
    periods = source["periods"]
    totals = defaultdict(lambda: defaultdict(lambda: [Decimal(0), Decimal(0), []]))
    groups = {
        d: defaultdict(lambda: defaultdict(lambda: [Decimal(0), []]))
        for d in ["region", "channel", "product"]
    }
    for r in rows:
        t = totals[r["currency"]][r["period"]]
        t[0] += r["sales"]
        t[1] += r["costAmount"]
        t[2].append(r["rowId"])
        for dimension in groups:
            g = groups[dimension][(r["currency"], r[dimension])][r["period"]]
            g[0] += r["sales"]
            g[1].append(r["rowId"])
    result = []
    for currency in sorted(totals):
        before, after = [totals[currency][p] for p in periods]
        result.append(
            {
                "currency": currency,
                "netSales": compare(before[0], after[0]),
                "grossProfit": compare(before[0] - before[1], after[0] - after[1]),
                "sourceRows": {periods[0]: before[2], periods[1]: after[2]},
            }
        )
    dimensions = {}
    for dimension, items in groups.items():
        values = []
        for (currency, name), by_period in items.items():
            before, after = [by_period[p] for p in periods]
            values.append(
                {
                    "currency": currency,
                    "value": name,
                    **compare(before[0], after[0]),
                    "sourceRows": {periods[0]: before[1], periods[1]: after[1]},
                }
            )
        dimensions[dimension] = sorted(
            values, key=lambda r: (r["currency"], Decimal(r["delta"]), r["value"])
        )
    return {
        "schemaVersion": "sales-diagnostic-output.v1",
        "synthetic": True,
        "metric": METRIC,
        "periods": periods,
        "sourceSnapshot": source_reference,
        "sourceDigest": canonical_digest(source),
        "source": source,
        "currencyComparisons": result,
        "dimensions": dimensions,
        "excludedRows": excluded,
        "limitations": [
            "SYNTHETIC_ONLY",
            "NO_CROSS_CURRENCY_SUM",
            "OBSERVATIONAL_NOT_CAUSAL",
            "NO_SALES_IMPROVEMENT_PROVEN",
        ],
        "businessConclusion": "UNDETERMINED",
    }


class SalesDiagnosticSkillExecutor:
    revision = ExecutorRevision(
        "sales-diagnostic-readonly", "1", canonical_digest(CONFIG)
    )

    def invoke(self, invocation_id, operation, inputs, timeout_ms):
        del timeout_ms
        if (
            operation not in OPERATIONS
            or not isinstance(inputs, dict)
            or inputs.get("schemaVersion") != "sales-diagnostic-input.v1"
            or inputs.get("synthetic") is not True
        ):
            fail("SALES_SKILL_CONTRACT_INVALID")
        source = inputs.get("source")
        if source is None:
            dependencies = inputs.get("dependencies")
            if isinstance(dependencies, dict) and dependencies:
                first = next(iter(dependencies.values()))
                if isinstance(first, dict):
                    source = first.get("source")
        ref = inputs.get("sourceSnapshot")
        if (
            not isinstance(ref, dict)
            or set(ref) != {"resource_id", "revision_id", "digest"}
            or not all(isinstance(v, str) and v for v in ref.values())
        ):
            fail("SALES_SOURCE_REFERENCE_REQUIRED")
        try:
            ExactReference.model_validate(ref)
        except ValueError:
            fail("SALES_SOURCE_REFERENCE_REQUIRED")
        if operation != "READ_DATA":
            deps = inputs.get("dependencies")
            if not isinstance(deps, dict) or not deps:
                fail("SALES_DEPENDENCY_REQUIRED")
            for report in deps.values():
                if (
                    not isinstance(report, dict)
                    or report.get("schemaVersion") != "sales-diagnostic-output.v1"
                    or report.get("sourceSnapshot") != ref
                    or report.get("sourceDigest") != canonical_digest(source)
                    or report.get("source") != source
                ):
                    fail("SALES_DEPENDENCY_SOURCE_MISMATCH")
        output = analyze_sales(source, ref)
        output["operation"] = operation
        if operation == "RENDER_REPORT":
            output["title"] = "销售变化诊断 · 固定合成数据"
        return SkillExecutorResult(True, output, "sales-diagnostic:" + invocation_id)


class NativeSalesTools:
    """Bounded tools for the existing governed Native loop, not an authority."""

    answer_schema: ClassVar[dict] = {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "reportDigest": {"type": "string"},
            "inspectedRowIds": {"type": "array", "items": {"type": "string"}},
            "businessAcceptance": {"type": "boolean", "enum": [False]},
        },
        "required": ["reportDigest", "inspectedRowIds", "businessAcceptance"],
    }

    def __init__(self, source, reference):
        from agent_runtime.native_loop import snapshot

        self.source, self.reference = snapshot(source), snapshot(reference)
        validate_source(self.source)
        self.rows = {
            row["values"]["rowId"]: row
            for row in verify_snapshot(self.source["snapshot"])["rows"]
        }
        self._report = None
        self.tools = tuple(self._tool(name) for name in NATIVE_SALES_CONTRACT["tools"])

    def _tool(self, name):
        from agent_runtime.native_loop import Tool, digest

        schema = {
            "type": "object",
            "properties": {},
            "required": [],
            "additionalProperties": False,
        }
        if name == "inspect_rows":
            schema["properties"] = {
                "rowIds": {
                    "type": "array",
                    "minItems": 1,
                    "maxItems": 32,
                    "uniqueItems": True,
                    "items": {"type": "string"},
                }
            }
            schema["required"] = ["rowIds"]
        descriptions = {
            "inspect_source": (
                "Read declared periods, tax-exclusive net-sales metric, "
                "currencies and limits."
            ),
            "summarize_sales": (
                "Compute each declared period by region/channel/product and currency; "
                "no FX or causal inference."
            ),
            "inspect_rows": (
                "Read exact original snapshot rows and source line numbers, "
                "including excluded rows."
            ),
            "build_report": (
                "Build the sales evidence report; first declared period is reference, "
                "second current, never business acceptance."
            ),
        }
        return Tool(
            name,
            "1",
            digest({"adapter": NATIVE_SALES_DIGEST, "tool": name, "schema": schema}),
            descriptions[name],
            schema,
            lambda args: self.validate(name, args),
        )

    def validate(self, name, arguments):
        if not isinstance(arguments, dict):
            raise ValueError("NATIVE_SALES_ARGUMENTS_INVALID")
        if name == "inspect_rows":
            ids = arguments.get("rowIds")
            if (
                set(arguments) != {"rowIds"}
                or not isinstance(ids, list)
                or not 1 <= len(ids) <= 32
                or any(not isinstance(i, str) or i not in self.rows for i in ids)
                or len(set(ids)) != len(ids)
            ):
                raise ValueError("NATIVE_SALES_ROW_SELECTION_INVALID")
        elif name not in NATIVE_SALES_CONTRACT["tools"] or arguments:
            raise ValueError("NATIVE_SALES_ARGUMENTS_INVALID")

    def invoke(self, name, arguments):
        from agent_runtime.native_loop import digest, snapshot

        self.validate(name, arguments)
        provenance = {
            "sourceSnapshot": self.reference,
            "sourceDigest": canonical_digest(self.source),
            "adapterDigest": NATIVE_SALES_DIGEST,
        }
        if name == "inspect_source":
            return snapshot(
                {
                    **provenance,
                    "metric": METRIC,
                    "periods": self.source["periods"],
                    "referencePeriod": self.source["periods"][0],
                    "currentPeriod": self.source["periods"][1],
                    "rowCount": len(self.rows),
                    "currencies": sorted(
                        {r["values"]["currency"] for r in self.rows.values()}
                    ),
                    "synthetic": True,
                    "limitations": [
                        "SYNTHETIC_ONLY",
                        "NO_CROSS_CURRENCY_SUM",
                        "OBSERVATIONAL_NOT_CAUSAL",
                    ],
                }
            )
        if name == "inspect_rows":
            return snapshot(
                {**provenance, "rows": [self.rows[i] for i in arguments["rowIds"]]}
            )
        report = analyze_sales(self.source, self.reference)
        required = sorted(
            {
                row_id
                for item in report["currencyComparisons"]
                for ids in item["sourceRows"].values()
                for row_id in ids
            }
            | {r["rowId"] for r in report["excludedRows"]}
        )
        if name == "summarize_sales":
            return snapshot(
                {
                    **provenance,
                    "periods": report["periods"],
                    "metric": METRIC,
                    "currencyComparisons": report["currencyComparisons"],
                    "dimensions": report["dimensions"],
                    "excludedRows": report["excludedRows"],
                    "requiredRowIds": required,
                }
            )
        report.update(
            provenance,
            operation="RENDER_REPORT",
            title="地区销售观察 · 固定合成快照",
            requiredRowIds=required,
        )
        report["reportDigest"] = digest(report)
        self._report = snapshot(report)
        return snapshot(report)

    def verify(self, context, answer):
        from agent_runtime.native_loop import digest

        from .sales_evaluation import CHECKS, evaluate_sales

        observations = [
            o for o in context["observations"] if o.get("kind") == "TOOL_RESULT"
        ]
        reports = [
            o.get("output") for o in observations if o.get("tool") == "build_report"
        ]
        if not reports or self._report is None:
            return {"passed": False, "missing": ["REPORT_REQUIRED"]}
        report = reports[-1]
        if report != self._report or report.get("reportDigest") != digest(
            {k: v for k, v in report.items() if k != "reportDigest"}
        ):
            return {"passed": False, "missing": ["REPORT_IDENTITY_MISMATCH"]}
        checks = {
            name: evaluate_sales(name, self.source, report, self.reference)[0]
            for name in CHECKS
        }
        if any(value != "SATISFIED" for value in checks.values()):
            return {"passed": False, "missing": ["INDEPENDENT_CHECK_FAILED"]}
        inspected = set()
        for observation in observations:
            if observation.get("tool") != "inspect_rows":
                continue
            value = observation.get("output")
            if (
                not isinstance(value, dict)
                or value.get("sourceSnapshot") != self.reference
                or value.get("sourceDigest") != canonical_digest(self.source)
                or value.get("adapterDigest") != NATIVE_SALES_DIGEST
            ):
                return {"passed": False, "missing": ["ROW_PROVENANCE_MISMATCH"]}
            for row in value.get("rows", []):
                row_id = (
                    row.get("values", {}).get("rowId")
                    if isinstance(row, dict)
                    else None
                )
                if row_id not in self.rows or row != self.rows[row_id]:
                    return {"passed": False, "missing": ["ROW_PROVENANCE_MISMATCH"]}
                inspected.add(row_id)
        if not set(report["requiredRowIds"]) <= inspected:
            return {"passed": False, "missing": ["ORIGINAL_ROWS_NOT_CHECKED"]}
        if answer != {
            "reportDigest": report["reportDigest"],
            "inspectedRowIds": report["requiredRowIds"],
            "businessAcceptance": False,
        }:
            return {"passed": False, "missing": ["ANSWER_EVIDENCE_MISMATCH"]}
        return {"passed": True, "checks": checks, "businessAcceptance": False}


NATIVE_SALES_CONTRACT = {
    "schemaVersion": "native-data-adapter.v1",
    "adapterId": "native-sales-diagnostic-readonly",
    "adapterRevision": "1",
    "sourceSchema": "sales-diagnostic-source.v1",
    "computation": CONFIG,
    "verification": "sales_evaluation.v1-five-checks",
    "tools": ["inspect_source", "summarize_sales", "inspect_rows", "build_report"],
    "effects": "READ_ONLY",
    "externalWrites": False,
    "finish": "INDEPENDENT_CHECKS_AND_ORIGINAL_SNAPSHOT_ROWS",
}
NATIVE_SALES_DIGEST = canonical_digest(NATIVE_SALES_CONTRACT)
