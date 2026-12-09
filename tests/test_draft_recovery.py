from types import SimpleNamespace

import pytest

from devflow.contracts import ReviewDraft
from devflow.contracts import TestFailure as FailureRecord
from devflow.contracts import TestResult as RunnerOutput
from devflow.demo import DEMO
from devflow.model import draft_failure_message
from devflow.review import ReviewOutputError, ReviewState, generate_draft, parse_review_result


def test_parse_review_result_recovers_structured_json_from_raw_text():
    result = SimpleNamespace(
        pydantic=None, json_dict=None, raw='```json\n{"summary":"No findings","findings":[]}\n```'
    )
    assert parse_review_result(result).summary == "No findings"


def test_parse_review_result_rejects_unstructured_text():
    result = SimpleNamespace(pydantic=None, json_dict=None, raw="Some unstructured text.")
    with pytest.raises(ReviewOutputError):
        parse_review_result(result)


def test_provider_errors_keep_request_and_response_details_private():
    class UpstreamError(Exception):
        status_code = 429

    wrapper = RuntimeError("Private repository contents")
    wrapper.__cause__ = UpstreamError("Secret response details")
    message = draft_failure_message("groq", wrapper)
    assert "Groq reached a rate or quota limit" in message
    assert "Private" not in message and "Secret" not in message


def test_provider_timeout_has_a_distinct_message():
    assert "timed out" in draft_failure_message("groq", TimeoutError())


async def test_generate_draft_passes_failure_logs_and_keeps_pr_changes_and_analysis(monkeypatch):
    from devflow import review

    monkeypatch.setenv("GROQ_API_KEY", "gsk_test_key")
    captured = {}

    class FakeCrew:
        async def akickoff(self, inputs):
            captured["evidence"] = inputs["evidence"]
            return SimpleNamespace(
                pydantic=ReviewDraft(
                    summary="Threshold uses strict greater-than and network probe is offline.",
                    changes_summary="Adds invoice discount logic and an offline network probe.",
                    findings=[],
                    test_failure_analysis=[
                        {
                            "test_name": "test_invoice.test_exact_discount_threshold",
                            "cause": "Strict > 10_000 skips the discount at 10_000 cents.",
                            "next_step": "Use >= 10_000 in invoice_total.",
                        }
                    ],
                ),
                json_dict=None,
                raw="",
            )

    monkeypatch.setattr(review, "reviewer", lambda _llm: FakeCrew())
    state = ReviewState(
        model_review=True,
        model_provider="groq",
        evidence=DEMO,
        tests=RunnerOutput(
            status="failed",
            message="Sandboxed pytest exited with code 1.",
            failure_logs=[
                FailureRecord(
                    node="test_invoice.test_exact_discount_threshold",
                    detail="AssertionError: 10000 != 9000",
                    output="subtotal=10000",
                )
            ],
        ),
    )
    assert await generate_draft(state)
    assert "AssertionError: 10000 != 9000" in captured["evidence"]
    assert state.draft.changes_summary.startswith("Adds invoice discount logic")
    assert len(state.draft.test_failure_analysis) == 1
    assert "Strict > 10_000" in state.draft.test_failure_analysis[0].cause
