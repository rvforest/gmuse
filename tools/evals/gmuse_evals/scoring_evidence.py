"""Capture the diff and effective context from an opted-in synthetic run."""

from gmuse.commit import GenerationContext
from gmuse.prompts import PROMPT_HISTORY_LIMIT
from pydantic import Field

from .schema import EvalModel

JUDGE_EVIDENCE_KEY = "judge_evidence"


class JudgeContext(EvalModel):
    """Style context shown to the candidate model."""

    history: list[str] = Field(default_factory=list)
    branch: dict[str, str] = Field(default_factory=dict)
    repository_instructions: str | None = None
    user_hint: str | None = None


class JudgeEvidence(EvalModel):
    """The reviewed fixture diff and context saved in the candidate sample."""

    staged_diff: str
    candidate_visible_diff: str | None = None
    context: JudgeContext


def capture_evidence(
    staged_diff: str, context: GenerationContext, user_hint: str | None
) -> JudgeEvidence:
    """Capture the canonical diff and the context used by the production prompt.

    Args:
        staged_diff: Exact staged diff before generation truncation.
        context: Effective repository context used by candidate generation.
        user_hint: Hint used by candidate generation, if supplied.

    Returns:
        Evidence for rubric judging a saved candidate.
    """
    history = (
        [commit.message for commit in context.history.commits[:PROMPT_HISTORY_LIMIT]]
        if context.history
        else []
    )
    branch = (
        {
            "type": context.branch_info.branch_type,
            "summary": context.branch_info.branch_summary,
        }
        if context.branch_info
        else {}
    )
    instructions = context.repo_instructions
    return JudgeEvidence(
        staged_diff=staged_diff,
        candidate_visible_diff=(
            context.diff.raw_diff if context.diff_was_truncated else None
        ),
        context=JudgeContext(
            history=history,
            branch={key: value for key, value in branch.items() if value},
            repository_instructions=(
                instructions.content if instructions and instructions.exists else None
            ),
            user_hint=user_hint or None,
        ),
    )
