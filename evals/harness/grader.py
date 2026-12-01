# pyright: reportUnknownMemberType=false, reportUnknownVariableType=false
# LangChain's structured-output runnable is loosely typed; the verdict is validated below.
"""Grade an answer against a reference answer with a model (design.md 11, grading).

Used for FinanceBench's text answers, where code can't decide correctness. The grader model is
config (``EVAL_GRADER_PROVIDER``, ``EVAL_GRADER_MODEL``), defaulting to the answer model; a
small local grader is noisy, so its scores are reported with that caveat until it's checked
against human labels (M4 follow-up). Figure questions never use it: code grades numbers.
"""

from typing import Any, Literal, Protocol

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import HumanMessage, SystemMessage
from pydantic import BaseModel, Field, ValidationError

from verified_rag.agent.models import build_chat_model
from verified_rag.config import Settings

GradeLabel = Literal["correct", "partial", "incorrect"]

_SYSTEM = """\
You grade an answer to a question about a company's filing against a reference answer.
- "correct": it agrees with the reference on the main point; extra true detail is fine.
- "partial": it agrees on part of the main point and contradicts none of it.
- "incorrect": it contradicts the reference, or misses its main point.
Numbers must agree with the reference after rounding. Answer with JSON only."""


class _Grade(BaseModel):
    label: GradeLabel
    reason: str = Field(default="", max_length=300)


class AnswerGrader(Protocol):
    def __call__(self, question: str, reference: str, answer: str) -> tuple[GradeLabel, str]: ...


class GraderError(RuntimeError):
    pass


class ModelAnswerGrader:
    def __init__(self, model: BaseChatModel) -> None:
        self._runnable: Any = model.with_structured_output(_Grade, method="json_schema")

    def __call__(self, question: str, reference: str, answer: str) -> tuple[GradeLabel, str]:
        messages = [
            SystemMessage(_SYSTEM),
            HumanMessage(f"QUESTION: {question}\n\nREFERENCE: {reference}\n\nANSWER: {answer}"),
        ]
        try:
            raw: Any = self._runnable.invoke(messages)
            grade = raw if isinstance(raw, _Grade) else _Grade.model_validate(raw)
        except (ValidationError, ValueError, TypeError) as exc:
            raise GraderError(f"grader returned an invalid grade: {exc}") from exc
        return grade.label, grade.reason


def grader_settings(settings: Settings) -> Settings:
    """The answer model's settings with the grader's provider and model swapped in."""
    update: dict[str, Any] = {}
    if settings.eval_grader_provider is not None:
        update["llm_provider"] = settings.eval_grader_provider
    if settings.eval_grader_model is not None:
        update["llm_model"] = settings.eval_grader_model
    return settings.model_copy(update=update)


def build_grader(settings: Settings) -> ModelAnswerGrader:
    return ModelAnswerGrader(build_chat_model(grader_settings(settings)))
