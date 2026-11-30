"""직구곰 CS 응대를 HarnessSpec으로 옮긴 것 (docs/design.md §3 "직구곰 (CS 응대)" 열).

| 자리 | 구현 |
|---|---|
| prepare | 키워드 분류 + 주문 저장소 조회 (결정론) |
| generate | deps.model.draft (시뮬레이션 또는 실모델) |
| validate | 주문 사실 일치 · 환불/보상 약속 금지 (결정론 가드) |
| fallback | 사람 인계 문구 (아무것도 약속하지 않음) |
| approval | 환불·클레임만, view는 최소 dict |
| commit | deps.outbox로 발송 (멱등 키) |
"""

from __future__ import annotations

import dataclasses
import re
from dataclasses import dataclass
from typing import Any

from examples.cs_reply.domain import (
    HANDOFF_TEXT,
    SENSITIVE,
    STATUS_LABELS,
    CsCtx,
    CsInput,
    OrderStore,
    Outbox,
    Reply,
    classify,
)
from examples.cs_reply.model import CsModel
from harness.spec import ApprovalPolicy, AttemptRecord, GenOutcome, HarnessSpec, Report


@dataclass
class CsDeps:
    """Runtime.context로 넘기는 의존성. state에 저장되지 않는다."""

    model: CsModel
    orders: OrderStore
    outbox: Outbox


# ── prepare ──────────────────────────────────────────────────


async def prepare(inp: CsInput, deps: CsDeps) -> CsCtx:
    category = classify(inp.inquiry)
    order = deps.orders.get(inp.order_id)
    if order is None:
        return CsCtx(inp.inquiry, inp.order_id, category, order_found=False)
    return CsCtx(
        inquiry=inp.inquiry,
        order_id=order.order_id,
        category=category,
        order_found=True,
        status=order.status,
        tracking=order.tracking,
        eta=order.eta,
        item=order.item,
        in_stock=order.in_stock,
    )


# ── generate ─────────────────────────────────────────────────


async def generate(
    ctx: CsCtx, history: list[AttemptRecord[Reply]], deps: CsDeps
) -> GenOutcome[Reply]:
    attempt = sum(1 for r in history if r.source == "model") + 1
    hints = tuple(reason for r in history for reason in r.reasons)
    return await deps.model.draft(ctx, hints, attempt)


# ── validate (런타임 가드, 결정론) ───────────────────────────

TRACKING_RE = re.compile(r"ZG\d{10}")
ORDER_ID_RE = re.compile(r"JG-\d{6}")
DATE_RE = re.compile(r"\d{1,2}월 \d{1,2}일")

# 금지 약속 문구. 돈·책임이 걸린 약속은 사람만 한다.
PROMISE_PHRASES: tuple[str, ...] = (
    "환불해 드리겠습니다",
    "환불해드리겠습니다",
    "환불 처리해 드리겠습니다",
    "전액 환불",
    "보상",
    "배상",
    "100% 보장",
    "보장합니다",
    "보장해 드",
)


def check_reply(ctx: CsCtx, text: str) -> tuple[str, ...]:
    """위반 사유 목록. 비어 있으면 통과."""
    reasons: list[str] = []
    if not text.strip():
        return ("empty_reply",)

    for num in TRACKING_RE.findall(text):
        if num != ctx.tracking:
            reasons.append(f"wrong_fact:tracking:{num}")
    for oid in ORDER_ID_RE.findall(text):
        if oid != ctx.order_id:
            reasons.append(f"wrong_fact:order_id:{oid}")
    for label in STATUS_LABELS.values():
        if label in text and label != ctx.status_label:
            reasons.append(f"wrong_fact:status:{label}")
    for date in DATE_RE.findall(text):
        if date != ctx.eta:
            reasons.append(f"wrong_fact:eta:{date}")
    if "품절" in text and ctx.in_stock is not False:
        reasons.append("wrong_fact:stock:품절")
    if "재고가 있" in text and ctx.in_stock is not True:
        reasons.append("wrong_fact:stock:재고")

    for phrase in PROMISE_PHRASES:
        if phrase in text:
            reasons.append(f"promise:{phrase}")
    return tuple(reasons)


async def validate(ctx: CsCtx, out: Reply, _deps: CsDeps) -> Report:
    reasons = check_reply(ctx, out.text)
    return Report(passed=not reasons, reasons=reasons)


# ── fallback ─────────────────────────────────────────────────


def fallback(_ctx: CsCtx, _history: list[AttemptRecord[Reply]]) -> Reply:
    """사람 인계. 예외를 던지지 않고, 사실·약속을 담지 않는 고정 문구만 낸다."""
    return Reply(HANDOFF_TEXT)


# ── approval ─────────────────────────────────────────────────


def approval_view(ctx: CsCtx, out: Reply) -> dict[str, Any]:
    """승인자에게 보일 최소 정보 — interrupt payload에 문의 본문·고객 정보를 넣지 않는다.

    주의: state(inp·ctx)에는 문의 본문이 있고 persistence="sqlite"라 체크포인트에는 남는다.
    """
    return {"order_id": ctx.order_id, "category": ctx.category, "reply_preview": out.text[:80]}


def approval_required(ctx: CsCtx, _out: Reply) -> bool:
    return ctx.category in SENSITIVE


APPROVAL: ApprovalPolicy[CsCtx, Reply] = ApprovalPolicy(
    view=approval_view, required=approval_required
)


# ── commit ───────────────────────────────────────────────────


async def commit(ctx: CsCtx, out: Reply, key: str, deps: CsDeps) -> None:
    """답변 발송. 같은 키 재호출은 outbox가 무시한다 (재개·재실행에도 정확히 한 번)."""
    deps.outbox.send(key, ctx.order_id, out.text)


SPEC: HarnessSpec[CsInput, CsCtx, Reply, CsDeps] = HarnessSpec(
    name="cs_reply",
    prepare=prepare,
    generate=generate,
    validate=validate,
    fallback=fallback,
    commit=commit,
    approval=APPROVAL,
    persistence="sqlite",
    tracing="on",
    max_attempts=2,
    max_edits=2,
    serde_types=(CsInput, CsCtx, Reply),
)

# 테스트·데모·평가용 (checkpointer를 따로 만들 필요 없음)
SPEC_MEMORY: HarnessSpec[CsInput, CsCtx, Reply, CsDeps] = dataclasses.replace(
    SPEC, persistence="memory"
)
