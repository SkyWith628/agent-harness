"""첨삭(Persona_ize 단순화) spec — 받는 사람에 맞게 말투를 바꾸되 사실은 그대로 둔다.

- prepare: 초안에서 보존 사실을 정규식으로 뽑고 지시문을 만든다
- generate: `deps.model` 호출. 재시도면 직전 시도에서 빠진 사실을 힌트로 넘긴다
- validate: 보존 사실이 결과에 모두 있는가 (정규화 비교)
- fallback: 원문 유지
- 개인정보: 저장 없음(persistence="none"), 추적 끔, trace에는 글자 수만 남긴다
"""

from __future__ import annotations

from dataclasses import dataclass

from examples.rewrite.domain import RewriteCtx, RewriteInput, RewriteOutput
from examples.rewrite.facts import contains_fact, extract_facts
from examples.rewrite.model import RewriteModel, RewriteRequest
from harness.spec import AttemptRecord, GenOutcome, HarnessSpec, ModelUnavailable, Report

MISSING = "missing:"  # validate 사유 접두사. generate가 이것을 읽어 힌트로 쓴다
EMPTY = "empty_output"

_FORMALITY_KO = {
    "casual": "편한 반말(해체)",
    "polite": "부드러운 존댓말(해요체)",
    "formal": "격식 있는 존댓말(합쇼체)",
}


@dataclass(frozen=True)
class RewriteDeps:
    """실행마다 넘기는 의존성. state에 들어가지 않는다."""

    model: RewriteModel


def build_prompt(inp: RewriteInput, facts: list[str]) -> str:
    """모델 지시문. 사례용으로 새로 쓴 짧은 문장이다."""
    fact_lines = "\n".join(f"- {f}" for f in facts) or "- (없음)"
    return (
        f"아래 초안을 '{inp.recipient}'에게 보낼 메시지로 다듬어라. "
        f"말투는 {_FORMALITY_KO[inp.formality]}로 맞춘다.\n"
        "숫자·날짜·시각·금액·이름·장소는 초안 그대로 두고, 새 사실이나 약속을 더하지 않는다.\n"
        "시각은 표기도 바꾸지 않는다('저녁 7시'를 '오후 7시'로 바꾸지 않는다).\n"
        "조건·제한·금지·거절(불가, 제외, 필수, 못 한다 등)은 뜻과 강도를 그대로 단정해서 쓴다. "
        "'어렵다', '~것 같다'처럼 완곡하게 낮추지 말고, 초안에 없는 조건을 덧붙이지 않는다.\n"
        "말투는 문장 끝까지 맞춘다. 반말·해요체로 바꿀 때 '~습니다/~입니다' 어미를 남기지 않고, "
        "해요체·합쇼체로 바꿀 때 반말 어미(~어, ~야, ~게)를 남기지 않는다.\n"
        "해요체·합쇼체에서는 ㅋㅋ·ㅎㅎ·ㅠ 같은 자음 이모티콘을 빼고, "
        "필요하면 감정을 말로 풀어 쓴다.\n"
        f"[반드시 그대로 둘 항목]\n{fact_lines}\n"
        f"[초안]\n{inp.draft}"
    )


def hints_from(history: list[AttemptRecord[RewriteOutput]]) -> list[str]:
    """직전 시도의 검증 실패 사유에서 빠진 사실을 꺼낸다."""
    if not history:
        return []
    last = history[-1]
    return [r.removeprefix(MISSING) for r in last.reasons if r.startswith(MISSING)]


async def prepare(inp: RewriteInput, _deps: RewriteDeps) -> RewriteCtx:
    facts = extract_facts(inp.draft)
    return RewriteCtx(
        draft=inp.draft,
        recipient=inp.recipient,
        formality=inp.formality,
        facts=facts,
        prompt=build_prompt(inp, facts),
    )


async def generate(
    ctx: RewriteCtx, history: list[AttemptRecord[RewriteOutput]], deps: RewriteDeps
) -> GenOutcome[RewriteOutput]:
    attempt = sum(1 for r in history if r.source == "model") + 1
    hints = hints_from(history)
    prompt = ctx.prompt
    if hints:
        prompt += "\n[직전 결과에서 빠지거나 바뀐 항목 — 이번에는 꼭 그대로 넣어라]\n" + "\n".join(
            f"- {h}" for h in hints
        )
    request = RewriteRequest(
        prompt=prompt,
        draft=ctx.draft,
        recipient=ctx.recipient,
        formality=ctx.formality,
        facts=list(ctx.facts),
        hints=hints,
        attempt=attempt,
    )
    try:
        reply = await deps.model.complete(request)
    except ModelUnavailable as e:
        return GenOutcome.unavailable(str(e))
    if reply.refused:
        return GenOutcome.refusal(reply.detail, reply.tokens)
    return GenOutcome.ok(RewriteOutput(reply.text), reply.tokens)


async def validate(ctx: RewriteCtx, out: RewriteOutput, _deps: RewriteDeps) -> Report:
    if not out.text.strip():
        return Report(False, (EMPTY,))
    missing = tuple(MISSING + f for f in ctx.facts if not contains_fact(out.text, f))
    return Report(not missing, missing)


def fallback(ctx: RewriteCtx, _history: list[AttemptRecord[RewriteOutput]]) -> RewriteOutput:
    """원문 유지. 예외를 던지지 않는다."""
    return RewriteOutput(ctx.draft)


def redact(out: RewriteOutput) -> dict[str, int]:
    return {"chars": len(out.text)}


SPEC: HarnessSpec[RewriteInput, RewriteCtx, RewriteOutput, RewriteDeps] = HarnessSpec(
    name="rewrite",
    prepare=prepare,
    generate=generate,
    validate=validate,
    fallback=fallback,
    persistence="none",  # 초안은 개인 메시지 — 체크포인트에 남기지 않는다
    tracing="off",
    max_attempts=2,  # 재생성 1회 (원본과 같다)
    redact=redact,
    serde_types=(RewriteInput, RewriteCtx, RewriteOutput),
)
