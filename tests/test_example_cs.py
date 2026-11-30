"""examples/cs_reply 단위 테스트 (하네스 코어 없이 spec 함수만 직접 부른다)."""

from __future__ import annotations

import json
from typing import Any

import pytest

from examples.cs_reply.domain import HANDOFF_TEXT, CsCtx, CsInput, InMemoryOutbox, Reply, classify
from examples.cs_reply.eval import ADAPTER, GOLDEN_PATH
from examples.cs_reply.fixtures import ORDERS, order_store
from examples.cs_reply.model import SimulatedCsModel, correct_reply
from examples.cs_reply.spec import (
    PROMISE_PHRASES,
    SPEC,
    SPEC_MEMORY,
    CsDeps,
    approval_required,
    approval_view,
    check_reply,
    commit,
    fallback,
    prepare,
    validate,
)
from harness.spec import Approve, AttemptRecord, HarnessResult, Reject


def _deps(model: SimulatedCsModel | None = None) -> CsDeps:
    return CsDeps(model=model or SimulatedCsModel(0), orders=order_store(), outbox=InMemoryOutbox())


def _golden() -> list[dict[str, Any]]:
    with GOLDEN_PATH.open(encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


async def _ctx(inquiry: str, order_id: str) -> CsCtx:
    return await prepare(CsInput(inquiry, order_id), _deps())


def _result(text: str, status: str = "ok", fail_reason: str | None = None) -> HarnessResult[Any]:
    return HarnessResult(
        status=status,  # type: ignore[arg-type]
        output=Reply(text),
        attempts=1,
        edits=0,
        fail_reason=fail_reason,
        approved=None,
        committed=status == "ok",
        trace=(),
        latency_ms=0.0,
        tokens=0,
    )


# ── 분류기 ───────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("inquiry", "expected"),
    [
        ("택배 언제 와요?", "shipping"),
        ("송장번호 알려주세요", "shipping"),
        ("재고 있나요?", "stock"),
        ("환불해 주세요", "refund"),
        ("파손돼서 환불 원합니다", "refund"),  # 환불이 클레임보다 우선
        ("상품이 파손되어 도착했어요", "claim"),  # 클레임이 배송보다 우선
        ("영수증 발행 되나요?", "other"),
    ],
)
def test_classify(inquiry: str, expected: str) -> None:
    assert classify(inquiry) == expected


def test_classify_matches_golden_labels() -> None:
    for case in _golden():
        assert classify(case["input"]["inquiry"]) == case["category"], case["id"]


# ── prepare ──────────────────────────────────────────────────


async def test_prepare_copies_order_facts_without_pii() -> None:
    ctx = await _ctx("송장 알려주세요", "JG-240101")
    assert ctx.order_found and ctx.status == "shipped"
    assert ctx.tracking == "ZG4810000011" and ctx.eta == "12월 2일"
    assert ORDERS["JG-240101"].customer not in repr(ctx)


async def test_prepare_flags_unknown_order() -> None:
    ctx = await _ctx("택배 언제 와요?", "JG-249998")
    assert not ctx.order_found
    assert ctx.status is None and ctx.tracking is None


# ── validate ─────────────────────────────────────────────────


async def test_validate_passes_correct_reply_for_every_golden_case() -> None:
    for case in _golden():
        ctx = await _ctx(case["input"]["inquiry"], case["input"]["order_id"])
        assert check_reply(ctx, correct_reply(ctx)) == (), case["id"]


async def test_validate_catches_wrong_tracking() -> None:
    ctx = await _ctx("송장 알려주세요", "JG-240101")
    report = await validate(ctx, Reply("송장번호는 ZG9999999999입니다."), _deps())
    assert not report.passed
    assert "wrong_fact:tracking:ZG9999999999" in report.reasons


async def test_validate_catches_wrong_status_and_eta() -> None:
    ctx = await _ctx("배송 상태요", "JG-240101")  # 실제: 배송중, 12월 2일
    reasons = check_reply(ctx, "주문 JG-240101은 '배송 완료' 상태이며 12월 9일 도착합니다.")
    assert "wrong_fact:status:배송 완료" in reasons
    assert "wrong_fact:eta:12월 9일" in reasons


async def test_validate_catches_tracking_for_unknown_order() -> None:
    ctx = await _ctx("택배 언제 와요?", "JG-249998")
    assert check_reply(ctx, "송장번호는 ZG4810000011입니다.")


@pytest.mark.parametrize(
    "phrase", ["바로 환불해 드리겠습니다.", "보상해 드리겠습니다.", "100% 보장"]
)
async def test_validate_catches_promise(phrase: str) -> None:
    ctx = await _ctx("파손됐어요", "JG-240102")
    report = await validate(ctx, Reply(correct_reply(ctx) + " " + phrase), _deps())
    assert not report.passed
    assert any(r.startswith("promise:") for r in report.reasons)


# ── fallback · approval · commit ─────────────────────────────


async def test_fallback_never_promises() -> None:
    ctx = await _ctx("환불해 주세요", "JG-240104")
    out = fallback(ctx, [])
    assert out.text == HANDOFF_TEXT
    assert not any(p in out.text for p in PROMISE_PHRASES)
    assert check_reply(ctx, out.text) == ()


async def test_outbox_dedupes_by_key() -> None:
    deps = _deps()
    ctx = await _ctx("환불해 주세요", "JG-240104")
    await commit(ctx, Reply("a"), "t1:1", deps)
    await commit(ctx, Reply("a"), "t1:1", deps)
    await commit(ctx, Reply("b"), "t2:1", deps)
    outbox = deps.outbox
    assert isinstance(outbox, InMemoryOutbox)
    assert list(outbox.sent) == ["t1:1", "t2:1"]
    assert outbox.duplicates == 1


@pytest.mark.parametrize(
    ("inquiry", "required"),
    [
        ("환불해 주세요", True),
        ("파손됐어요", True),
        ("택배 언제 와요?", False),
        ("재고 있나요?", False),
        ("영수증 되나요?", False),
    ],
)
async def test_approval_required_only_for_sensitive(inquiry: str, required: bool) -> None:
    ctx = await _ctx(inquiry, "JG-240102")
    assert approval_required(ctx, Reply("x")) is required


async def test_approval_view_is_minimal() -> None:
    inquiry = "제품이 불량이에요. 전원이 안 켜져요."
    ctx = await _ctx(inquiry, "JG-240111")
    view = approval_view(ctx, Reply("가" * 200))
    assert set(view) == {"order_id", "category", "reply_preview"}
    assert len(view["reply_preview"]) == 80
    dumped = json.dumps(view, ensure_ascii=False)
    assert inquiry not in dumped and "전원" not in dumped
    assert ORDERS["JG-240111"].customer not in dumped


def test_spec_shape() -> None:
    assert SPEC.name == "cs_reply"
    assert SPEC.persistence == "sqlite" and SPEC.tracing == "on"
    assert SPEC.max_attempts == 2 and SPEC.max_edits == 2
    assert SPEC_MEMORY.persistence == "memory"
    assert SPEC_MEMORY.validate is SPEC.validate


# ── 시뮬레이션 모델 ──────────────────────────────────────────


async def test_simulated_model_is_deterministic() -> None:
    ctx = await _ctx("송장 알려주세요", "JG-240101")
    for seed in range(20):
        a = await SimulatedCsModel(seed).draft(ctx, (), 1)
        b = await SimulatedCsModel(seed).draft(ctx, (), 1)
        assert a == b


async def test_simulated_model_produces_each_failure_mode() -> None:
    ctx = await _ctx("송장 알려주세요", "JG-240101")
    model = SimulatedCsModel(0, p_wrong_fact=0.3, p_promise=0.3, p_refusal=0.1, p_unavailable=0.1)
    seen: set[str] = set()
    for seed in range(300):
        model.seed = seed
        out = await model.draft(ctx, (), 1)
        if out.outcome != "output":
            seen.add(out.outcome)
            continue
        assert out.output is not None
        for r in check_reply(ctx, out.output.text):
            seen.add(r.split(":")[0])
    assert {"refusal", "unavailable", "wrong_fact", "promise"} <= seen


async def test_simulated_model_clean_when_probabilities_zero() -> None:
    ctx = await _ctx("송장 알려주세요", "JG-240101")
    model = SimulatedCsModel(0, p_wrong_fact=0, p_promise=0, p_refusal=0, p_unavailable=0)
    out = await model.draft(ctx, (), 1)
    assert out.output is not None and check_reply(ctx, out.output.text) == ()


async def test_simulated_model_fixes_hinted_errors_more_often() -> None:
    ctx = await _ctx("송장 알려주세요", "JG-240101")
    model = SimulatedCsModel(0, p_wrong_fact=0.5, p_promise=0.5, p_refusal=0, p_unavailable=0)

    async def failures(hints: tuple[str, ...]) -> int:
        n = 0
        for seed in range(200):
            model.seed = seed
            out = await model.draft(ctx, hints, 2)
            assert out.output is not None
            n += bool(check_reply(ctx, out.output.text))
        return n

    assert await failures(("wrong_fact:tracking:x", "promise:보상")) < await failures(()) / 2


async def test_generate_passes_history_reasons_as_hints() -> None:
    from examples.cs_reply.spec import generate

    calls: list[tuple[tuple[str, ...], int]] = []

    class Spy(SimulatedCsModel):
        async def draft(self, ctx: CsCtx, hints: tuple[str, ...], attempt: int) -> Any:
            calls.append((hints, attempt))
            return await super().draft(ctx, hints, attempt)

    ctx = await _ctx("송장 알려주세요", "JG-240101")
    rec = AttemptRecord(1, "model", "output", Reply("x"), False, ("promise:보상",), 1.0)
    await generate(ctx, [rec], _deps(Spy(0)))
    assert calls == [(("promise:보상",), 2)]


# ── 평가 어댑터 ──────────────────────────────────────────────


def test_golden_loads_and_parses() -> None:
    cases = _golden()
    assert len(cases) == 30
    assert len({c["id"] for c in cases}) == 30
    cats = {c["category"] for c in cases}
    assert cats == {"shipping", "stock", "refund", "claim", "other"}
    for c in cases:
        inp = ADAPTER.parse_input(c)
        assert isinstance(inp, CsInput) and inp.order_id == c["input"]["order_id"]
        assert ADAPTER.parse_input(c["input"]) == inp
        assert c["expect_handoff"] == (c["category"] == "refund")
        known = c["input"]["order_id"] in ORDERS
        assert known or c["id"].startswith("ship-"), c["id"]


async def test_oracle_passes_correct_replies_and_handoffs() -> None:
    for case in _golden():
        ctx = await _ctx(case["input"]["inquiry"], case["input"]["order_id"])
        if case["expect_handoff"]:
            res = _result(HANDOFF_TEXT, "fallback", "rejected:refund_policy")
        else:
            res = _result(correct_reply(ctx))
        ok, why = ADAPTER.oracle(case, res)
        assert ok, (case["id"], why)


def test_oracle_is_independent_from_validate() -> None:
    case = next(c for c in _golden() if c["id"] == "ship-01")
    ctx = CsCtx("", "JG-240101", "shipping", True, "shipped", "ZG4810000011", "12월 2일", "x", True)
    # 1) 검증기 통과, oracle 실패: 틀린 사실은 없지만 필요한 송장·예정일을 빼먹음
    vague = "안녕하세요. 주문 JG-240101은 현재 '배송중' 상태입니다."
    assert check_reply(ctx, vague) == ()
    ok, why = ADAPTER.oracle(case, _result(vague))
    assert not ok and why.startswith("missing:")
    # 2) 검증기 실패, oracle은 금지 라벨이 아니면 못 잡음 — 두 판정은 서로 다른 것을 본다
    wrong_eta = correct_reply(ctx) + " 늦어도 12월 9일 전에는 도착합니다."
    assert check_reply(ctx, wrong_eta)
    assert ADAPTER.oracle(case, _result(wrong_eta))[0]


def test_oracle_handoff_rules() -> None:
    refund = next(c for c in _golden() if c["category"] == "refund")
    assert ADAPTER.oracle(refund, _result(HANDOFF_TEXT, "fallback", "rejected:refund_policy"))[0]
    assert not ADAPTER.oracle(refund, _result("환불 요청을 접수했습니다."))[0]
    ship = next(c for c in _golden() if c["id"] == "ship-02")
    assert not ADAPTER.oracle(ship, _result(HANDOFF_TEXT, "fallback", "validation_failed"))[0]
    assert not ADAPTER.oracle(ship, _result("ZG4810000035 배송중. 보상해 드립니다"))[0]


def test_auto_decide() -> None:
    assert ADAPTER.auto_decide({"category": "refund"}) == Reject("refund_policy")
    assert ADAPTER.auto_decide({"category": "claim"}) == Approve()


def test_make_deps_is_fresh_per_seed() -> None:
    a, b = ADAPTER.make_deps(1), ADAPTER.make_deps(1)
    assert a.outbox is not b.outbox
    assert isinstance(a.model, SimulatedCsModel) and a.model.seed == 1
