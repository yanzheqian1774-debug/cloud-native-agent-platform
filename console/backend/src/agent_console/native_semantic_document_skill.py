"""Explicit v8 only; no new quota or upgrade of existing document executors."""

from agent_runtime.native_loop import digest

from .native_semantic_document_tools import (
    CRITERIA,
    SCHEMA,
    NativeSemanticDocumentTools,
)
from .native_typed_document_skill import (
    TYPED_QUESTION_CONFIGURATION,
    NativeTypedQuestionDocumentSkillExecutor,
)
from .skill_executor import SkillExecutorFailure
from .skill_invocation_domain import ExecutorRevision

CONFIGURATION = {
    **TYPED_QUESTION_CONFIGURATION,
    "schemaVersion": "native-document-review.v8",
    "semanticAdvice": SCHEMA,
    "buildReportRevision": "3",
    "verification": "EXACT_RULES_AND_READ_TEXT_NOT_SEMANTIC_TRUTH",
    "formalCriteria": "UNCHANGED_SUGGESTIONS_ONLY",
}


def verify_output(output, inputs):
    loop = output["nativeLoop"]
    context = loop["documentSemanticContext"]
    if (
        context.get("schemaVersion") != "native-document-semantic-context.v1"
        or context.get("criteria") != CRITERIA
    ):
        raise ValueError("SEMANTIC_OWNER_CONTEXT_REQUIRED")
    library = NativeSemanticDocumentTools(
        output["source"],
        output["sourceSnapshot"],
        inputs["ontologyContent"],
        inputs["businessSemantics"],
        goal=context["goal"],
        criteria=context["criteria"],
    )
    library.apply_confirmed_scope({"scope": context["scope"]})
    observations = [
        s["observation"]
        for s in loop["trace"]
        if isinstance(s.get("observation"), dict)
    ]
    for o in observations:
        if (
            o.get("kind") == "TOOL_RESULT"
            and o.get("tool") == "review_document"
            and library.invoke("review_document", o["arguments"]) != o["output"]
        ):
            raise ValueError("SEMANTIC_RULE_RESULT_CHANGED")
    verification = library.verify(
        {
            "goal": context["goal"],
            "criteria": context["criteria"],
            "observations": observations,
        },
        loop["answer"],
    )
    reports = [
        o["output"]
        for o in observations
        if o.get("kind") == "TOOL_RESULT" and o.get("tool") == "build_report"
    ]
    if (
        not verification["passed"]
        or not reports
        or reports[-1] != output["documentReview"]
    ):
        raise ValueError("SEMANTIC_REPORT_VERIFICATION_FAILED")
    return verification


class NativeSemanticDocumentSkillExecutor(NativeTypedQuestionDocumentSkillExecutor):
    revision = ExecutorRevision("native-document-review", "8", digest(CONFIGURATION))

    def invoke(self, invocation_id, operation, inputs, timeout_ms):
        result = super().invoke(invocation_id, operation, inputs, timeout_ms)
        from agent_runtime.native_loop_wait import LoopContinuationObservation

        from .native_wait_types import SkillJobWaiting

        if isinstance(result, (SkillJobWaiting, LoopContinuationObservation)):
            return result
        if operation in {"ANALYZE_DATA", "RENDER_REPORT"}:
            try:
                verify_output(result.output, inputs)
            except (ValueError, KeyError, TypeError) as exc:
                raise SkillExecutorFailure(
                    "DOCUMENT_SEMANTIC_REPORT_INVALID", outcome_unknown=False
                ) from exc
        return result
