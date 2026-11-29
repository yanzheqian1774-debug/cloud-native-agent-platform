"""Explicit adoption and readback, unavailable without the successor owner."""

from typing import Literal

from fastapi import Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from .authority_contracts import AuthorityError
from .draft_assistance import DraftAssistanceError
from .private_conversation import ConversationError
from .workbench_bff import PREFIX


class AdoptionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    requestKey: str = Field(min_length=1, max_length=128)


class CatalogueSelectionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: Literal["catalogue-source-selection.v1"]
    requestKey: str = Field(min_length=1, max_length=100)
    invocationId: str = Field(min_length=1, max_length=256)
    expectedInvocationVersion: int = Field(ge=1)
    frameDigest: str = Field(pattern=r"^[a-f0-9]{64}$")
    candidateToken: str = Field(min_length=1, max_length=256)
    expectedJournalVersion: int = Field(ge=0)
    expectedGoalId: str | None = Field(max_length=256)
    expectedPreviousSelectionDigest: str | None = Field(pattern=r"^[a-f0-9]{64}$")


class CatalogueInferenceSelectionRequest(CatalogueSelectionRequest):
    version: Literal["catalogue-source-selection.v2-inference"]
    basis: Literal["SYSTEM_INFERENCE_NOT_USER_CONFIRMATION"]
    sourceDecisionDigest: str = Field(pattern=r"^[a-f0-9]{64}$")


class MultisourceSelectionRequest(CatalogueSelectionRequest):
    version: Literal["catalogue-source-selection.v3-multisource"]


class MultisourceInferenceSelectionRequest(CatalogueInferenceSelectionRequest):
    version: Literal["catalogue-source-selection.v3-multisource-inference"]


def install(app, authenticate, csrf):
    path = (
        f"{PREFIX}/conversations/{{conversation}}/understanding-results/"
        "{message}/adoption"
    )

    def invoke(
        request,
        conversation,
        message,
        key,
        *,
        write,
        selection=None,
        selection_read=False,
        selection_version=None,
    ):
        session, context = authenticate(request)
        if write:
            csrf(request, session)
        from .test_subject_dispatch import selection_for

        owner = (
            selection_for(app, context)
            if selection is not None or selection_read
            else getattr(app.state, "understanding_adoption", None)
        )
        if (
            selection_read
            and selection_version
            in {
                "catalogue-source-selection.v1",
                "catalogue-source-selection.v2-inference",
            }
            and getattr(getattr(owner, "port", None), "protocol", None)
            == "catalogue-multisource.v1"
        ):
            resolver = getattr(app.state, "retained_catalogue_selection_for", None)
            if resolver is not None:
                try:
                    owner = resolver(context, conversation, key)
                except (DraftAssistanceError, AuthorityError, ConversationError):
                    owner = None
        if owner is None:
            return JSONResponse(
                status_code=404,
                content={"reasonCode": "UNDERSTANDING_ADOPTION_UNAVAILABLE"},
            )
        try:
            action = owner.apply if write else owner.read
            return {
                "result": action(
                    context,
                    conversation,
                    message,
                    selection if selection is not None else key,
                )
            }
        except ConversationError as exc:
            return JSONResponse(
                status_code=exc.status, content={"reasonCode": exc.reason}
            )
        except DraftAssistanceError as exc:
            code = 404 if exc.reason_code.endswith("NOT_FOUND") else 409
            return JSONResponse(
                status_code=code, content={"reasonCode": exc.reason_code}
            )
        except AuthorityError:
            return JSONResponse(
                status_code=403,
                content={"reasonCode": "UNDERSTANDING_ADOPTION_ACCESS_DENIED"},
            )

    @app.get(path)
    def read(
        request: Request,
        conversation: str,
        message: str,
        requestKey: str,
        selectionVersion: Literal[
            "catalogue-source-selection.v1",
            "catalogue-source-selection.v2-inference",
            "catalogue-source-selection.v3-multisource",
            "catalogue-source-selection.v3-multisource-inference",
        ]
        | None = None,
    ):
        return invoke(
            request,
            conversation,
            message,
            requestKey,
            write=False,
            selection_read=selectionVersion is not None,
            selection_version=selectionVersion,
        )

    @app.post(path)
    def apply(
        request: Request,
        conversation: str,
        message: str,
        body: AdoptionRequest
        | CatalogueSelectionRequest
        | CatalogueInferenceSelectionRequest
        | MultisourceSelectionRequest
        | MultisourceInferenceSelectionRequest,
    ):
        return invoke(
            request,
            conversation,
            message,
            body.requestKey,
            write=True,
            selection=body.model_dump()
            if isinstance(body, CatalogueSelectionRequest)
            else None,
        )
