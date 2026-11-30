"""사람 승인 — interrupt 재개 값의 포장과 결정 해석 (docs/design.md §4.6).

approve 노드는 재개 시 처음부터 다시 실행되므로, 여기 함수는 전부 부수효과 없는 순수 함수다.
"""

from __future__ import annotations

from typing import Any, TypedDict

from harness.spec import Approve, Decision, Edit, Reject

TIMEOUT_REASON = "timeout"


class ResumePayload(TypedDict):
    """Command(resume=...)로 넘기는 값. 체크포인트(pending write)에 남는다.

    하네스 자체 타입(Approve 등)을 넣지 않고 기본 타입으로 풀어 둔다 — 엄격 msgpack 모드
    (LANGGRAPH_STRICT_MSGPACK)에서도 복원되게. Edit의 output만 사용자 타입 O다.
    """

    kind: str  # "approve" | "reject" | "edit"
    reason: str
    output: Any
    timeout: bool  # expire()로 끝냈으면 True → fail_reason="timeout"


def make_payload(decision: Decision, *, timeout: bool = False) -> ResumePayload:
    if isinstance(decision, Approve):
        return {"kind": "approve", "reason": "", "output": None, "timeout": timeout}
    if isinstance(decision, Reject):
        return {"kind": "reject", "reason": decision.reason, "output": None, "timeout": timeout}
    if isinstance(decision, Edit):
        return {"kind": "edit", "reason": "", "output": decision.output, "timeout": timeout}
    raise TypeError(f"Decision은 Approve | Reject | Edit 중 하나여야 한다: {type(decision)!r}")


def unpack_payload(value: Any) -> tuple[Decision, bool]:
    """interrupt()가 돌려준 재개 값을 Decision으로 되살린다. Decision을 그대로 받아도 된다."""
    if isinstance(value, Approve | Reject | Edit):
        return value, False
    if isinstance(value, dict):
        kind, timeout = value.get("kind"), bool(value.get("timeout", False))
        if kind == "approve":
            return Approve(), timeout
        if kind == "reject":
            return Reject(str(value.get("reason", ""))), timeout
        if kind == "edit":
            return Edit(value.get("output")), timeout
    raise TypeError(f"알 수 없는 재개 값: {value!r}")


def interpret(
    decision: Decision,
    *,
    timeout: bool,
    edits: int,
    max_edits: int,
    passed: bool | None,
) -> dict[str, Any]:
    """결정 하나를 state 갱신분으로 바꾼다. 출력 교체(Edit)는 호출자(approve 노드)가 붙인다.

    - Approve: 현재 후보가 검증을 통과했을 때만 finalize. 검증 실패한 수정본을 승인하면
      fail-closed로 fail_reason="validation_failed".
    - Reject: fail_reason="rejected:<사유>", expire()면 "timeout".
    - Edit: 수정 한도(max_edits)를 넘으면 fail_reason="edit_limit".
    """
    if isinstance(decision, Approve):
        update: dict[str, Any] = {"decision_kind": "approve"}
        if passed is not True:
            update["fail_reason"] = "validation_failed"
        return update
    if isinstance(decision, Reject):
        reason = TIMEOUT_REASON if timeout else f"rejected:{decision.reason}"
        return {"decision_kind": "reject", "fail_reason": reason}
    if edits >= max_edits:
        return {"decision_kind": "edit", "fail_reason": "edit_limit"}
    return {"decision_kind": "edit"}
