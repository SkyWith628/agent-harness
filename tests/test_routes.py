"""갈림길 순수 함수 단위 테스트."""

from typing import Any

import pytest

from harness import routes


def st(**kw: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "attempts": 1,
        "max_attempts": 2,
        "edits": 0,
        "max_edits": 2,
        "outcome": "output",
        "source": "model",
        "passed": True,
        "needs_approval": False,
        "decision_kind": None,
        "fail_reason": None,
    }
    base.update(kw)
    return base


@pytest.mark.parametrize(
    ("kw", "expected"),
    [
        ({"outcome": "output"}, "validate"),
        ({"outcome": "refusal", "attempts": 1}, "generate"),
        ({"outcome": "refusal", "attempts": 2}, "fallback"),
        ({"outcome": "unavailable", "attempts": 1}, "fallback"),
    ],
)
def test_after_generate(kw: dict[str, Any], expected: str) -> None:
    assert routes.after_generate(st(**kw)) == expected


@pytest.mark.parametrize(
    ("kw", "expected"),
    [
        ({"passed": True}, "finalize"),
        ({"passed": True, "needs_approval": True}, "approve"),
        ({"passed": False, "attempts": 1}, "generate"),
        ({"passed": False, "attempts": 2}, "fallback"),
        ({"passed": False, "attempts": 1, "fail_reason": "validator_error"}, "fallback"),
        # 사람 수정본
        ({"passed": True, "source": "human_edit", "needs_approval": True}, "finalize"),
        ({"passed": False, "source": "human_edit", "edits": 1}, "approve"),
        ({"passed": False, "source": "human_edit", "edits": 2}, "fallback"),
    ],
)
def test_after_validate(kw: dict[str, Any], expected: str) -> None:
    assert routes.after_validate(st(**kw)) == expected


@pytest.mark.parametrize(
    ("kw", "expected"),
    [
        ({"decision_kind": "approve"}, "finalize"),
        ({"decision_kind": "edit"}, "validate"),
        ({"decision_kind": "reject", "fail_reason": "rejected:x"}, "fallback"),
        ({"decision_kind": "edit", "fail_reason": "edit_limit"}, "fallback"),
        ({"decision_kind": "approve", "fail_reason": "validation_failed"}, "fallback"),
    ],
)
def test_after_approve(kw: dict[str, Any], expected: str) -> None:
    assert routes.after_approve(st(**kw)) == expected


@pytest.mark.parametrize(
    ("kw", "expected"),
    [
        ({"fail_reason": "timeout"}, "timeout"),
        ({"outcome": "refusal"}, "refusal"),
        ({"outcome": "unavailable"}, "unavailable"),
        ({"outcome": "output", "passed": False}, "validation_failed"),
        ({"source": "human_edit", "passed": False}, "edit_limit"),
    ],
)
def test_fallback_reason(kw: dict[str, Any], expected: str) -> None:
    assert routes.fallback_reason(st(**kw)) == expected


def test_routes_do_not_mutate_state() -> None:
    s = st(passed=False)
    before = dict(s)
    routes.after_generate(s)
    routes.after_validate(s)
    routes.after_approve(st(decision_kind="approve"))
    assert s == before
