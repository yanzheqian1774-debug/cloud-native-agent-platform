"""Versioned model advice; exact text verification is never semantic approval."""

import json
from dataclasses import replace
from typing import Annotated, Literal

from agent_runtime.native_loop import digest
from pydantic import BaseModel, ConfigDict, Field, model_validator

from .native_document_rule_tools import NativeDocumentRuleTools

SCHEMA = "document-semantic-advice.v1"
CRITERIA = [
    "Apply exact published rules; separately propose cited goal-scoped advice "
    "and criteria. No semantic truth or business acceptance is asserted."
]


class Value(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Citation(Value):
    documentId: str = Field(min_length=1, max_length=200)
    documentDigest: str = Field(pattern="^[0-9a-f]{64}$")
    startLine: int = Field(ge=1)
    endLine: int = Field(ge=1)
    quote: str = Field(min_length=1, max_length=180)


class Finding(Value):
    kind: Literal[
        "POSSIBLE_AMBIGUITY",
        "POSSIBLE_CONFLICT",
        "INFORMATION_GAP_TO_CONFIRM",
        "CONTEXTUAL_RECOMMENDATION",
    ]
    statement: str = Field(min_length=1, max_length=200)
    citationIndices: Annotated[
        list[Annotated[int, Field(ge=0, le=5)]], Field(min_length=1, max_length=3)
    ]
    coverageDocumentIds: Annotated[list[str], Field(max_length=2)]


class Criterion(Value):
    criterion: str = Field(min_length=1, max_length=200)
    rationale: str = Field(min_length=1, max_length=200)
    citationIndices: Annotated[
        list[Annotated[int, Field(ge=0, le=5)]], Field(min_length=1, max_length=3)
    ]


class Proposal(Value):
    schemaVersion: Literal["document-semantic-proposal.v1"]
    state: Literal[
        "ISSUES_SUGGESTED", "NO_ADDITIONAL_ISSUE_IDENTIFIED_BY_MODEL", "NOT_ASSESSED"
    ]
    citations: Annotated[list[Citation], Field(max_length=6)]
    findings: Annotated[list[Finding], Field(max_length=3)]
    criterionSuggestions: Annotated[list[Criterion], Field(max_length=3)]
    limitations: Annotated[
        list[Annotated[str, Field(min_length=1, max_length=200)]],
        Field(min_length=1, max_length=3),
    ]

    @model_validator(mode="after")
    def honest(self):
        if (
            len(
                json.dumps(
                    self.model_dump(mode="json"),
                    ensure_ascii=False,
                    separators=(",", ":"),
                ).encode()
            )
            > 6000
        ):
            raise ValueError("SEMANTIC_PROPOSAL_BYTE_LIMIT")
        if (self.state == "ISSUES_SUGGESTED") != bool(self.findings):
            raise ValueError("SEMANTIC_STATE_INCONSISTENT")
        if self.state == "NOT_ASSESSED" and self.criterionSuggestions:
            raise ValueError("SEMANTIC_STATE_INCONSISTENT")
        return self


def proposal_schema():
    original = Proposal.model_json_schema()
    definitions = original.pop("$defs", {})

    def inline(v):
        if isinstance(v, dict):
            if "$ref" in v:
                return inline(definitions[v["$ref"].split("/")[-1]])
            return {k: inline(x) for k, x in v.items() if k not in {"title", "default"}}
        if isinstance(v, list):
            return [inline(x) for x in v]
        return v

    return inline(original)


class NativeSemanticDocumentTools(NativeDocumentRuleTools):
    def __init__(self, source, reference, content, binding, *, goal, criteria):
        if (
            not isinstance(goal, str)
            or not goal
            or len(goal) > 8192
            or criteria != CRITERIA
        ):
            raise ValueError("SEMANTIC_OWNER_GOAL_REQUIRED")
        self.goal, self.criteria = goal, list(criteria)
        super().__init__(source, reference, content, binding)
        self.answer_schema = {
            **self.answer_schema,
            "properties": {
                **self.answer_schema["properties"],
                "semanticReviewDigest": {"type": "string"},
            },
            "required": [*self.answer_schema["required"], "semanticReviewDigest"],
        }

    def _tool(self, name):
        original = super()._tool(name)
        if name != "build_report":
            return original
        schema = {
            "type": "object",
            "properties": {"proposal": proposal_schema()},
            "required": ["proposal"],
            "additionalProperties": False,
        }
        return replace(
            original,
            revision="3",
            digest=digest(
                {"adapter": SCHEMA, "schema": schema, "base": original.digest}
            ),
            input_schema=schema,
            validate=lambda args: self.validate(name, args),
            description=(
                "Build exact rule results plus concise cited model advice/criteria. "
                "Use only exact read lines/digests; not approval or semantic truth. "
                "Proposal UTF-8 JSON is at most 6000 bytes. "
                "FINISH copies actual completionAnswer."
            ),
        )

    def validate(self, name, args):
        if name != "build_report":
            return super().validate(name, args)
        if not isinstance(args, dict) or set(args) != {"proposal"}:
            raise ValueError("SEMANTIC_REPORT_ARGUMENTS")
        Proposal.model_validate(args["proposal"])

    def _citations(self, items, allowed):
        result = []
        for item in items:
            v = item.model_dump()
            document = self.documents.get(item.documentId)
            if (
                document is None
                or item.documentId not in allowed
                or digest(document) != item.documentDigest
            ):
                raise ValueError("SEMANTIC_CITATION_SOURCE_CHANGED")
            lines = document["text"].splitlines()
            if (
                not 1 <= item.startLine <= item.endLine <= len(lines)
                or item.endLine - item.startLine >= 16
            ):
                raise ValueError("SEMANTIC_CITATION_RANGE_INVALID")
            if "\n".join(lines[item.startLine - 1 : item.endLine]) != item.quote:
                raise ValueError("SEMANTIC_CITATION_TEXT_CHANGED")
            result.append(v)
        return result

    def report(self, proposal):
        value = Proposal.model_validate(proposal)
        if not self.reviewed or self.reviewed["scope"] != self.confirmed_scope:
            raise ValueError("SEMANTIC_EXACT_RULE_REVIEW_REQUIRED")
        allowed = {self.reviewed["documentId"], self.reviewed["policyId"]}
        checked_citations = self._citations(value.citations, allowed)

        def selected(indices):
            if len(set(indices)) != len(indices) or any(
                i >= len(checked_citations) for i in indices
            ):
                raise ValueError("SEMANTIC_CITATION_INDEX_INVALID")
            return [checked_citations[i] for i in indices]

        findings = []
        for f in value.findings:
            if (
                len(set(f.coverageDocumentIds)) != len(f.coverageDocumentIds)
                or not set(f.coverageDocumentIds) <= allowed
            ):
                raise ValueError("SEMANTIC_COVERAGE_SOURCE_CHANGED")
            findings.append(
                {
                    **f.model_dump(exclude={"citationIndices"}),
                    "citations": selected(f.citationIndices),
                    "origin": "MODEL_INFERENCE_ADVISORY",
                    "semanticTruthVerified": False,
                }
            )
        criteria = [
            {
                **c.model_dump(exclude={"citationIndices"}),
                "citations": selected(c.citationIndices),
                "state": "SUGGESTED_NOT_ADOPTED",
            }
            for c in value.criterionSuggestions
        ]
        semantic = {
            "schemaVersion": SCHEMA,
            "origin": "MODEL_INFERENCE_ADVISORY",
            "goalDigest": digest(self.goal),
            "internalCriteriaDigest": digest(self.criteria),
            "formalCriteriaChanged": False,
            "technicalReportStatus": "GENERATED",
            "semanticAssessmentStatus": (
                "NOT_ASSESSED"
                if value.state == "NOT_ASSESSED"
                else "ASSESSED_SELECTED_DOCUMENTS_ONLY"
            ),
            "coverage": {
                "kind": "SELECTED_DOCUMENTS_ONLY",
                "documents": [
                    {
                        "documentId": d,
                        "documentDigest": digest(self.documents[d]),
                        "lineCount": len(self.documents[d]["text"].splitlines()),
                    }
                    for d in sorted(allowed)
                ],
                "wholeCorpusAssessed": False,
            },
            "sourceSnapshot": self.reference,
            "sourceDigest": digest(self.source),
            "scope": self.confirmed_scope,
            "state": value.state,
            "findings": findings,
            "criterionSuggestions": criteria,
            "limitations": value.limitations,
            "citationVerification": "EXACT_TEXT_ONLY",
            "semanticTruthVerified": False,
            "businessAcceptance": False,
        }
        if len(json.dumps(semantic, ensure_ascii=False).encode()) > 8192:
            raise ValueError("SEMANTIC_REPORT_LIMIT")
        result = {
            "sourceSnapshot": self.reference,
            "sourceDigest": digest(self.source),
            **self.reviewed,
            "semanticReview": semantic,
            "businessConclusion": "UNDETERMINED",
        }
        result["reportDigest"] = digest(result)
        result["completionAnswer"] = {
            k: result[k]
            for k in ["reportDigest", "scope", "missingSections", "incompleteSections"]
        }
        result["completionAnswer"]["semanticReviewDigest"] = digest(semantic)
        if len(json.dumps(result, ensure_ascii=False).encode()) > 16384:
            raise ValueError("SEMANTIC_REPORT_LIMIT")
        return result

    def invoke(self, name, args):
        if name != "build_report":
            return super().invoke(name, args)
        self.validate(name, args)
        return self.report(args["proposal"])

    def verify(self, context, answer):
        try:
            if (
                context.get("goal") != self.goal
                or context.get("criteria") != self.criteria
            ):
                raise ValueError("SEMANTIC_GOAL_CHANGED")
            observations = context["observations"]
            reports = [
                o
                for o in observations
                if o.get("kind") == "TOOL_RESULT" and o.get("tool") == "build_report"
            ]
            if not reports:
                raise ValueError("SEMANTIC_REPORT_REQUIRED")
            last = reports[-1]
            expected = self.invoke("build_report", last["arguments"])
            reads = {
                o["arguments"]["id"]
                for o in observations
                if o.get("kind") == "TOOL_RESULT"
                and o.get("tool") == "read_document"
                and o.get("output") == self.invoke("read_document", o["arguments"])
            }
            needed = {expected["documentId"], expected["policyId"]}
            for f in expected["semanticReview"]["findings"]:
                needed.update(f["coverageDocumentIds"])
                needed.update(c["documentId"] for c in f["citations"])
            for c in expected["semanticReview"]["criterionSuggestions"]:
                needed.update(x["documentId"] for x in c["citations"])
            return {
                "passed": expected["semanticReview"]["state"] != "NOT_ASSESSED"
                and last["output"] == expected
                and answer == expected["completionAnswer"]
                and needed <= reads,
                "businessAcceptance": False,
                "semanticTruthVerified": False,
                "missing": (
                    ["SEMANTIC_REVIEW_NOT_ASSESSED"]
                    if expected["semanticReview"]["state"] == "NOT_ASSESSED"
                    else []
                ),
            }
        except (ValueError, TypeError, KeyError, IndexError):
            return {
                "passed": False,
                "missing": ["EXACT_CITED_ADVISORY_AND_READS_REQUIRED"],
                "businessAcceptance": False,
                "semanticTruthVerified": False,
            }
