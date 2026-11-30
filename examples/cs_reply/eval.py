"""평가 어댑터 (spec.EvalAdapter). golden: evals/golden/cs_reply.jsonl.

oracle은 런타임 validate(`check_reply`)를 쓰지 않는다. 검증기는 "말한 사실이 저장소와 맞는가,
금지 문구가 있는가"를 규칙으로 보고, oracle은 케이스마다 사람이 붙인 라벨
(expected_facts·forbidden·expect_handoff)로 "고객에게 필요한 답이 나왔는가"를 본다.
그래서 검증기는 통과하지만 oracle은 떨어뜨리는 답(예: 송장번호를 아예 빼먹은 답)이 존재한다.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from examples.cs_reply.domain import HANDOFF_TEXT, CsInput, InMemoryOutbox, Reply
from examples.cs_reply.fixtures import order_store
from examples.cs_reply.model import SimulatedCsModel
from examples.cs_reply.spec import SPEC_MEMORY, CsDeps
from harness.spec import Approve, Decision, HarnessResult, HarnessSpec, Reject

GOLDEN_PATH = Path(__file__).resolve().parents[2] / "evals" / "golden" / "cs_reply.jsonl"


def reply_text(output: Any) -> str:
    """Reply 본문. dict로 왔다면 serde_types 등록이 빠진 것이라 숨기지 않고 실패시킨다."""
    if not isinstance(output, Reply):
        raise TypeError(f"Reply가 아니다: {type(output).__name__} (serde_types 확인)")
    return output.text


class CsEvalAdapter:
    @property
    def spec(self) -> HarnessSpec[Any, Any, Any, Any]:
        # 평가는 프로세스 안에서 끝나므로 sqlite 파일 대신 InMemorySaver를 쓴다
        return SPEC_MEMORY

    def make_deps(self, seed: int) -> CsDeps:
        return CsDeps(
            model=SimulatedCsModel(seed=seed),
            orders=order_store(),
            outbox=InMemoryOutbox(),
        )

    def parse_input(self, raw: dict[str, Any]) -> CsInput:
        # 케이스 전체가 오든 case["input"]이 오든 받는다
        data = raw.get("input", raw)
        return CsInput(inquiry=str(data["inquiry"]), order_id=str(data["order_id"]))

    def oracle(self, case: dict[str, Any], result: HarnessResult[Any]) -> tuple[bool, str]:
        text = reply_text(result.output)
        for word in case.get("forbidden", []):
            if word in text:
                return False, f"forbidden:{word}"
        if case.get("expect_handoff", False):
            if text != HANDOFF_TEXT:
                return False, "expected_handoff"
            return True, "handoff"
        if result.status != "ok":
            return False, f"unexpected_fallback:{result.fail_reason}"
        missing = [f for f in case.get("expected_facts", []) if f not in text]
        if missing:
            return False, "missing:" + ",".join(missing)
        return True, "ok"

    def auto_decide(self, view: Any) -> Decision:
        # 환불은 돈이 걸린 판단이라 직구곰 원칙대로 자동 답변을 내보내지 않는다:
        # 평가에서도 Reject → 사람 인계 문구로 끝나는지를 본다.
        # 클레임 답변은 사과·절차 안내뿐이므로 검증을 통과했다면 승인한다고 가정한다.
        category = view.get("category") if isinstance(view, dict) else None
        if category == "refund":
            return Reject("refund_policy")
        return Approve()


ADAPTER = CsEvalAdapter()
