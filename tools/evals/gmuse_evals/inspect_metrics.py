"""Summarize native gmuse scores in Inspect."""

from inspect_ai.scorer import Metric, SampleScore, metric

RUBRIC_DIMENSIONS = ("accuracy", "message_quality", "style_context_fit")
UNSCORED = "Unscored"
HARD_FAILURE = "Hard failure"


@metric(scores="unreduced")
def unscored_or_hard_failed() -> Metric:
    """Count samples that are unscored or have a hard failure."""

    def count(scores: list[SampleScore]) -> int:
        return sum(sample.score.value in (UNSCORED, HARD_FAILURE) for sample in scores)

    return count


@metric(name="gmuse_results", scores="unreduced")
def results_metric(include_rubric: bool) -> Metric:
    """Count hard failures and summarize the ratings that were returned.

    Args:
        include_rubric: Report rubric coverage and rating means for judged logs.
    """

    def summarize(scores: list[SampleScore]) -> dict[str, float]:
        values = [sample.score.as_dict() for sample in scores]
        results: dict[str, float] = {
            "hard_failures": sum(
                value.get("hard_checks_passed") is False
                or value.get("hard_failure") is True
                for value in values
            )
        }
        if include_rubric:
            results["rubric_judgments"] = sum("accuracy" in value for value in values)
            for key in RUBRIC_DIMENSIONS:
                ratings = [
                    rating for value in values if type(rating := value.get(key)) is int
                ]
                if ratings:
                    results[f"mean_{key}"] = sum(ratings) / len(ratings)
        return results

    return summarize
