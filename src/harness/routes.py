"""갈림길 — 상태만 보는 순수 함수 (docs/design.md §2).

모델이 라우팅하지 않는다. 노드가 필요한 판단 재료(outcome·passed·needs_approval·fail_reason 등)를
state에 써 두고, 갈림길은 그 값만 읽어 다음 노드 이름을 돌려준다. 상한(max_attempts·max_edits)도
prepare 단계에서 state에 넣어 두므로 spec을 몰라도 된다.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Literal

PREPARE = "prepare"
GENERATE = "generate"
VALIDATE = "validate"
APPROVE = "approve"
FINALIZE = "finalize"
FALLBACK = "fallback"

AfterGenerate = Literal["validate", "generate", "fallback"]
AfterValidate = Literal["approve", "finalize", "generate", "fallback"]
AfterApprove = Literal["finalize", "validate", "fallback"]

State = Mapping[str, Any]


def _attempts_left(state: State) -> bool:
    return int(state["attempts"]) < int(state["max_attempts"])


def after_generate(state: State) -> AfterGenerate:
    """output → validate / refusal + 기회 → generate / unavailable 또는 기회 없음 → fallback."""
    outcome = state["outcome"]
    if outcome == "output":
        return "validate"
    if outcome == "refusal" and _attempts_left(state):
        return "generate"
    return "fallback"


def after_validate(state: State) -> AfterValidate:
    """통과 → approve·finalize / 실패 + 기회 → generate(모델)·approve(사람) / 그 외 fallback.

    - 검증기 예외(fail_reason="validator_error")는 기회가 남아도 곧장 fallback (fail-closed).
    - 사람 수정본(source="human_edit")이 통과하면 수정 자체를 승인으로 보고 finalize.
    - 사람 수정본이 실패하면 수정 기회(edits < max_edits)가 남았을 때 approve로 돌아가 다시 묻는다.
      기회가 없으면 fallback(fail_reason="edit_limit").
    """
    if state.get("fail_reason") == "validator_error":
        return "fallback"
    if state["passed"]:
        if state["source"] == "model" and state["needs_approval"]:
            return "approve"
        return "finalize"
    if state["source"] == "human_edit":
        if int(state["edits"]) < int(state["max_edits"]):
            return "approve"
        return "fallback"
    if _attempts_left(state):
        return "generate"
    return "fallback"


def after_approve(state: State) -> AfterApprove:
    """Approve → finalize / Edit → validate / Reject·한도 초과·검증 실패본 승인 → fallback.

    approve 노드가 결정을 해석해 fail_reason을 채워 두므로(rejected:<사유>·timeout·edit_limit·
    validation_failed), fail_reason이 있으면 무조건 fallback이다.
    """
    if state.get("fail_reason"):
        return "fallback"
    kind = state["decision_kind"]
    if kind == "approve":
        return "finalize"
    if kind == "edit":
        return "validate"
    return "fallback"


def fallback_reason(state: State) -> str:
    """fallback 도착 시 fail_reason. 노드가 이미 채웠으면 그대로, 아니면 마지막 상태로 판단."""
    reason = state.get("fail_reason")
    if reason:
        return str(reason)
    if state.get("source") == "human_edit":
        return "edit_limit"  # 수정본이 검증 실패했고 수정 기회도 없음
    outcome = state.get("outcome")
    if outcome == "refusal":
        return "refusal"
    if outcome == "unavailable":
        return "unavailable"
    return "validation_failed"
