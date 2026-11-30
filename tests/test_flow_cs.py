"""cs_reply를 실제 Harness로 돌리는 흐름 테스트 (승인 대기 → 재개, 정확히 한 번 발송).

코어(Harness·harness.testing)가 아직 없는 브랜치에서는 통째로 건너뛴다.

발송 규칙 (docs/design.md §2: fallback → END, commit은 finalize에서만)
- Approve / 자동 답변 통과 → finalize에서 commit → outbox에 정확히 한 번
- Reject / 검증 실패 / 장애 → fallback(사람 인계 문구)로 끝나고 **발송하지 않는다**.
  인계 건은 담당자 큐로 가고, 고객 연락은 담당자가 한다 (자동 발송 = 부수효과 지점이 둘이 됨).
"""

from __future__ import annotations

import inspect
from typing import Any

import pytest

from examples.cs_reply.domain import HANDOFF_TEXT, CsInput, InMemoryOutbox, Reply
from examples.cs_reply.eval import ADAPTER, reply_text
from examples.cs_reply.fixtures import order_store
from examples.cs_reply.model import SimulatedCsModel
from examples.cs_reply.spec import SPEC_MEMORY, CsDeps
from harness import Approve, Edit, HarnessResult, Pending, Reject


def _core_ready() -> bool:
    try:
        import harness.testing  # noqa: F401

        from harness import Harness

        Harness(SPEC_MEMORY)
    except (ImportError, NotImplementedError):
        return False
    return True


pytestmark = pytest.mark.skipif(not _core_ready(), reason="코어 통합 전")


def _deps(**probs: float) -> CsDeps:
    p = {"p_wrong_fact": 0.0, "p_promise": 0.0, "p_refusal": 0.0, "p_unavailable": 0.0} | probs
    return CsDeps(model=SimulatedCsModel(0, **p), orders=order_store(), outbox=InMemoryOutbox())


def _outbox(deps: CsDeps) -> InMemoryOutbox:
    assert isinstance(deps.outbox, InMemoryOutbox)
    return deps.outbox


def _harness() -> Any:
    from harness import Harness

    return Harness(SPEC_MEMORY)


REFUND = CsInput("환불해 주세요. 마음이 바뀌었어요.", "JG-240104")
CLAIM = CsInput("상품이 파손되어 도착했어요.", "JG-240102")
SHIPPING = CsInput("송장번호 좀 알려주세요.", "JG-240105")


async def test_shipping_auto_reply_commits_once() -> None:
    h, deps = _harness(), _deps()
    res = await h.run(SHIPPING, deps=deps, thread_id="ship-1")
    assert isinstance(res, HarnessResult)
    assert res.status == "ok" and res.committed and res.approved is None
    assert "ZG4810000035" in reply_text(res.output)
    assert len(_outbox(deps).sent) == 1


async def test_refund_approve_commits_exactly_once() -> None:
    h, deps = _harness(), _deps()
    pending = await h.run(REFUND, deps=deps, thread_id="refund-approve")
    assert isinstance(pending, Pending)
    assert set(pending.view) == {"order_id", "category", "reply_preview"}
    assert pending.view["category"] == "refund"
    assert REFUND.inquiry not in str(pending.view)
    assert not _outbox(deps).sent  # 승인 전에는 아무것도 안 보낸다

    res = await h.resume("refund-approve", Approve(), deps=deps)
    assert isinstance(res, HarnessResult)
    assert res.status == "ok" and res.approved is True and res.committed
    outbox = _outbox(deps)
    assert len(outbox.sent) == 1 and outbox.duplicates == 0
    (key,) = outbox.sent
    assert key.startswith("refund-approve:")


async def test_refund_reject_hands_off_without_sending() -> None:
    h, deps = _harness(), _deps()
    assert isinstance(await h.run(REFUND, deps=deps, thread_id="refund-reject"), Pending)
    res = await h.resume("refund-reject", Reject("refund_policy"), deps=deps)
    assert isinstance(res, HarnessResult)
    assert res.status == "fallback" and res.approved is False
    assert res.fail_reason == "rejected:refund_policy"
    assert reply_text(res.output) == HANDOFF_TEXT
    assert not res.committed and not _outbox(deps).sent


async def test_claim_edit_then_approve_sends_edited_text() -> None:
    h, deps = _harness(), _deps()
    assert isinstance(await h.run(CLAIM, deps=deps, thread_id="claim-edit"), Pending)
    edited = Reply(
        "불편을 드려 죄송합니다. 주문 JG-240102 건은 담당자가 사진 확인 후 연락드립니다."
    )
    res = await h.resume("claim-edit", Edit(edited), deps=deps)
    # Edit은 다시 validate → 다시 승인 대기
    assert isinstance(res, Pending)
    assert res.view["reply_preview"] == edited.text[:80]
    res = await h.resume("claim-edit", Approve(), deps=deps)
    assert isinstance(res, HarnessResult)
    assert res.status == "ok" and res.edits == 1 and res.committed
    assert [m.text for m in _outbox(deps).sent.values()] == [edited.text]


async def test_expire_is_reject_timeout() -> None:
    h, deps = _harness(), _deps()
    assert isinstance(await h.run(CLAIM, deps=deps, thread_id="claim-expire"), Pending)
    res = await h.expire("claim-expire", deps=deps)
    assert isinstance(res, HarnessResult)
    assert res.status == "fallback" and res.fail_reason == "rejected:timeout"
    assert reply_text(res.output) == HANDOFF_TEXT and not _outbox(deps).sent


async def test_model_outage_falls_back_without_sending() -> None:
    h, deps = _harness(), _deps(p_unavailable=1.0)
    res = await h.run(SHIPPING, deps=deps, thread_id="outage")
    assert isinstance(res, HarnessResult)
    assert res.status == "fallback" and res.fail_reason == "unavailable"
    assert reply_text(res.output) == HANDOFF_TEXT and not _outbox(deps).sent


async def test_promise_every_time_falls_back() -> None:
    h, deps = _harness(), _deps(p_promise=1.0)
    res = await h.run(SHIPPING, deps=deps, thread_id="promise")
    assert isinstance(res, HarnessResult)
    assert res.status == "fallback" and res.fail_reason == "validation_failed"
    assert res.attempts == SPEC_MEMORY.max_attempts
    assert not _outbox(deps).sent


async def test_spec_contract() -> None:
    from harness.testing import assert_spec_contract

    # assert_spec_contract의 키워드 이름은 코어 확정 전이라, 받는 이름만 골라 넘긴다
    candidates: dict[str, Any] = {
        "inp": SHIPPING,
        "sample_input": SHIPPING,
        "sample": SHIPPING,
        "deps": _deps(),
        "make_deps": lambda: _deps(),
        "deps_factory": lambda: _deps(),
        "adapter": ADAPTER,
    }
    params = inspect.signature(assert_spec_contract).parameters
    kwargs = {k: v for k, v in candidates.items() if k in params}
    outcome = assert_spec_contract(SPEC_MEMORY, **kwargs)
    if inspect.isawaitable(outcome):  # 동기·비동기 어느 쪽으로 확정돼도 돌게
        await outcome
