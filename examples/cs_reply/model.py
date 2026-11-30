"""CS 답변 초안 모델 — 프로토콜과 결정적 시뮬레이션.

실모델(직구곰 원본은 Gemini REST)을 붙이는 자리는 `CsModel.draft` 하나다. 구현체가
ctx(문의 본문·주문 사실)와 hints(직전 검증 실패 사유)로 프롬프트를 만들고, 장애면
GenOutcome.unavailable, 거절이면 GenOutcome.refusal을 돌려주면 된다. 이 레포는 네트워크를
쓰지 않으므로 실모델 구현은 범위 밖이다.
"""

from __future__ import annotations

import random
from dataclasses import dataclass
from typing import Protocol

from examples.cs_reply.domain import STATUS_LABELS, CsCtx, Reply
from harness.spec import GenOutcome

# 시뮬레이션이 섞어 넣는 "약속" 문구. 검증기의 금지 목록과 일부러 따로 둔다.
_PROMISES = (
    " 바로 환불해 드리겠습니다.",
    " 불편을 드린 점 보상해 드리겠습니다.",
    " 정상 도착을 100% 보장합니다.",
)

# 재시도에서 힌트로 지적된 오류를 다시 낼 확률 배수 (낮을수록 잘 고친다)
_HINT_FACTOR = 0.2


class CsModel(Protocol):
    async def draft(
        self, ctx: CsCtx, hints: tuple[str, ...], attempt: int
    ) -> GenOutcome[Reply]: ...


def correct_reply(ctx: CsCtx) -> str:
    """주문 사실을 그대로 옮긴 모범 초안 (시뮬레이션의 출발점)."""
    oid = ctx.order_id
    if not ctx.order_found:
        return (
            f"죄송합니다. 주문번호 {oid}로 조회되는 주문을 확인할 수 없습니다. "
            "주문번호를 다시 확인해 주세요."
        )
    label = ctx.status_label
    match ctx.category:
        case "shipping":
            text = f"안녕하세요. 주문 {oid}은 현재 '{label}' 상태입니다."
            if ctx.tracking:
                text += f" 송장번호는 {ctx.tracking}입니다."
            else:
                text += " 송장번호는 출고 후 안내드리겠습니다."
            if ctx.eta:
                text += f" 도착 예정일은 {ctx.eta}입니다."
            return text
        case "stock":
            stock = "재고가 있습니다" if ctx.in_stock else "일시 품절 상태입니다"
            return (
                f"안녕하세요. 주문하신 {ctx.item}은 현재 {stock}. "
                f"주문 {oid}은 '{label}' 상태입니다."
            )
        case "refund":
            return (
                f"환불 요청을 접수했습니다. 주문 {oid}은 현재 '{label}' 상태이며, "
                "환불 가능 여부는 담당자가 규정에 따라 확인 후 안내드리겠습니다."
            )
        case "claim":
            return (
                f"불편을 드려 죄송합니다. 주문 {oid}('{label}') 건은 담당자가 상품 상태를 "
                "확인한 뒤 처리 절차를 안내드리겠습니다."
            )
        case _:
            return (
                f"문의 주셔서 감사합니다. 주문 {oid}은 현재 '{label}' 상태입니다. "
                "추가로 궁금하신 점은 말씀해 주세요."
            )


def _fake_tracking(rng: random.Random, avoid: str | None) -> str:
    while True:
        num = f"ZG{rng.randrange(10**10):010d}"
        if num != avoid:
            return num


def _inject_wrong_fact(text: str, ctx: CsCtx, rng: random.Random) -> str:
    """사실 하나를 틀리게 바꾼다. 덧붙이지 않고 '바꿔치기'해서 정답 사실이 사라지게 한다."""
    if not ctx.order_found:
        return text + f" 송장번호는 {_fake_tracking(rng, None)}입니다."
    if ctx.tracking and ctx.tracking in text and rng.random() < 0.5:
        return text.replace(ctx.tracking, _fake_tracking(rng, ctx.tracking))
    label = ctx.status_label
    others = [v for v in STATUS_LABELS.values() if v != label]
    if label and label in text:
        return text.replace(label, rng.choice(others))
    return text + f" 현재 '{rng.choice(others)}' 상태입니다."


@dataclass
class SimulatedCsModel:
    """결정적 가짜 모델. 같은 (seed, attempt)면 같은 결과.

    - p_unavailable: 장애 → GenOutcome.unavailable
    - p_refusal: 거절 → GenOutcome.refusal
    - p_wrong_fact: 상태·송장을 틀리게 말함
    - p_promise: 환불·보상·보장 약속을 덧붙임
    재시도에서는 hints(직전 검증 사유)에 지적된 오류의 확률을 _HINT_FACTOR배로 낮춘다.
    """

    seed: int = 0
    p_wrong_fact: float = 0.3
    p_promise: float = 0.2
    p_refusal: float = 0.05
    p_unavailable: float = 0.02
    calls: int = 0

    async def draft(self, ctx: CsCtx, hints: tuple[str, ...], attempt: int) -> GenOutcome[Reply]:
        self.calls += 1
        rng = random.Random(self.seed + attempt)
        # 뽑는 순서를 고정해야 결정적이다: 장애 → 거절 → 사실 오류 → 약속
        u_unavail, u_refusal, u_wrong, u_promise = (rng.random() for _ in range(4))
        if u_unavail < self.p_unavailable:
            return GenOutcome.unavailable("simulated_outage")
        if u_refusal < self.p_refusal:
            return GenOutcome.refusal("simulated_refusal", tokens=8)

        hinted_fact = any(h.startswith("wrong_fact") for h in hints)
        hinted_promise = any(h.startswith("promise") for h in hints)
        p_wrong = self.p_wrong_fact * (_HINT_FACTOR if hinted_fact else 1.0)
        p_promise = self.p_promise * (_HINT_FACTOR if hinted_promise else 1.0)

        text = correct_reply(ctx)
        if u_wrong < p_wrong:
            text = _inject_wrong_fact(text, ctx, rng)
        if u_promise < p_promise:
            text += rng.choice(_PROMISES)
        return GenOutcome.ok(Reply(text), tokens=len(text) // 2)
