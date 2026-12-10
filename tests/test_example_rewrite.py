"""첨삭 사례 단위 테스트 — 하네스 코어 없이 spec 함수를 직접 부른다."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from examples.rewrite.domain import RewriteCtx, RewriteInput, RewriteOutput
from examples.rewrite.eval import ADAPTER
from examples.rewrite.facts import contains_fact, extract_facts
from examples.rewrite.model import RewriteRequest, SimulatedRewriteModel, apply_formality
from examples.rewrite.spec import (
    SPEC,
    RewriteDeps,
    fallback,
    generate,
    hints_from,
    prepare,
    validate,
)
from harness.spec import AttemptRecord, HarnessResult, ModelUnavailable, Status

GOLDEN = Path(__file__).resolve().parents[1] / "evals" / "golden" / "rewrite.jsonl"


def _cases() -> list[dict[str, Any]]:
    return [json.loads(line) for line in GOLDEN.read_text(encoding="utf-8").splitlines() if line]


def _perfect() -> RewriteDeps:
    return RewriteDeps(
        SimulatedRewriteModel(seed=0, p_drop_fact=0, p_refusal=0, p_unavailable=0, p_tone_slip=0)
    )


def _result(text: str, status: Status = "ok") -> HarnessResult[Any]:
    return HarnessResult(status, RewriteOutput(text), 1, 0, None, None, False, (), 0.0, 0)


def _record(reasons: tuple[str, ...]) -> AttemptRecord[RewriteOutput]:
    return AttemptRecord(1, "model", "output", RewriteOutput("x"), False, reasons, 0.0)


# ── 사실 추출 ────────────────────────────────────────────────


def test_extract_facts_kinds() -> None:
    draft = '12월 5일 오후 3시 30분에 "한빛상사"로 35,000원, 사과 3개. @민지 한빛로 42 3층'
    facts = extract_facts(draft)
    assert facts == [
        "12월 5일",
        "오후 3시 30분",
        "한빛상사",
        "35,000원",
        "3개",
        "@민지",
        "한빛로 42",
        "3층",
    ]


def test_extract_facts_no_overlap_and_dedup() -> None:
    facts = extract_facts("2박 3일, 12월 8일부터 12월 8일까지")
    assert facts == ["2박", "3일", "12월 8일"]  # '8일'을 따로 잡지 않는다


def test_contains_fact_normalizes_space_and_commas() -> None:
    assert contains_fact("오후3시에 35000원", "오후 3시")
    assert contains_fact("오후3시에 35000원", "35,000원")
    assert not contains_fact("총 15,000원", "5,000원")  # 숫자 경계
    assert contains_fact("한빛로 42 3층", "한빛로 42")


# ── prepare / validate / fallback ───────────────────────────


async def test_prepare_builds_serializable_ctx() -> None:
    inp = RewriteInput("내일 오후 2시에 5만 원 보낼게.", "팀장님", "formal")
    ctx = await prepare(inp, _perfect())
    assert ctx.facts == ["오후 2시", "5만 원"]
    assert "팀장님" in ctx.prompt and "오후 2시" in ctx.prompt
    assert all(isinstance(f, str) for f in ctx.facts)


async def test_validate_reports_missing_facts() -> None:
    ctx = RewriteCtx("d", "팀장님", "formal", facts=["오후 2시", "5만 원"])
    ok = await validate(ctx, RewriteOutput("오후 2시에 5만 원 보내겠습니다."), _perfect())
    assert ok.passed and ok.reasons == ()
    bad = await validate(ctx, RewriteOutput("오후 3시에 5만 원 보내겠습니다."), _perfect())
    assert not bad.passed and bad.reasons == ("missing:오후 2시",)
    empty = await validate(ctx, RewriteOutput("  "), _perfect())
    assert not empty.passed


def test_fallback_returns_original_draft() -> None:
    ctx = RewriteCtx("원문 그대로 ㅋㅋ", "친구", "casual")
    assert fallback(ctx, [_record(("missing:x",))]) == RewriteOutput("원문 그대로 ㅋㅋ")


def test_spec_settings() -> None:
    assert SPEC.name == "rewrite"
    assert SPEC.persistence == "none" and SPEC.tracing == "off"
    assert SPEC.max_attempts == 2 and SPEC.approval is None and SPEC.commit is None
    assert SPEC.redact is not None
    assert SPEC.redact(RewriteOutput("12345")) == {"chars": 5}


# ── generate / 시뮬레이션 모델 ───────────────────────────────


def test_apply_formality() -> None:
    assert apply_formality("3시에 보자 ㅋㅋ", "casual") == "3시에 보자 ㅋㅋ"
    assert apply_formality("3시에 보자 ㅋㅋ", "polite") == "3시에 봬요."
    assert apply_formality("가능해?", "formal") == "안녕하십니까. 가능합니까? 감사합니다."


def _req(attempt: int = 1, hints: list[str] | None = None) -> RewriteRequest:
    draft = "12월 5일 오후 3시에 35,000원 보내 줘. 회의실 501호야."
    return RewriteRequest(
        prompt="p",
        draft=draft,
        recipient="팀장님",
        formality="formal",
        facts=extract_facts(draft),
        hints=hints or [],
        attempt=attempt,
    )


async def test_simulated_model_deterministic() -> None:
    for seed in range(20):
        a = SimulatedRewriteModel(seed=seed, p_drop_fact=0.5, p_refusal=0.2, p_unavailable=0)
        b = SimulatedRewriteModel(seed=seed, p_drop_fact=0.5, p_refusal=0.2, p_unavailable=0)
        assert await a.complete(_req()) == await b.complete(_req())


async def test_simulated_model_attempt_changes_stream() -> None:
    m = SimulatedRewriteModel(seed=3, p_drop_fact=0.5, p_refusal=0, p_unavailable=0)
    outs = {(await m.complete(_req(attempt=a))).text for a in range(1, 10)}
    assert len(outs) > 1


async def test_simulated_model_refusal_and_outage() -> None:
    refuse = SimulatedRewriteModel(seed=1, p_refusal=1.0, p_unavailable=0)
    assert (await refuse.complete(_req())).refused
    down = SimulatedRewriteModel(seed=1, p_unavailable=1.0)
    with pytest.raises(ModelUnavailable):
        await down.complete(_req())


async def test_generate_maps_outcomes() -> None:
    ctx = await prepare(RewriteInput("3시에 보자", "친구", "casual"), _perfect())
    ok = await generate(ctx, [], _perfect())
    assert ok.outcome == "output" and ok.output == RewriteOutput("3시에 보자")
    down = await generate(ctx, [], RewriteDeps(SimulatedRewriteModel(p_unavailable=1.0)))
    assert down.outcome == "unavailable"
    refused = await generate(
        ctx, [], RewriteDeps(SimulatedRewriteModel(p_refusal=1.0, p_unavailable=0))
    )
    assert refused.outcome == "refusal"


class _Spy:
    def __init__(self) -> None:
        self.requests: list[RewriteRequest] = []

    async def complete(self, request: RewriteRequest) -> Any:
        self.requests.append(request)
        return await SimulatedRewriteModel(p_unavailable=0, p_refusal=0).complete(request)


async def test_generate_passes_missing_facts_as_hints() -> None:
    spy = _Spy()
    ctx = await prepare(RewriteInput("오후 3시에 5만 원", "팀장님", "formal"), _perfect())
    history = [_record(("missing:5만 원",))]
    assert hints_from(history) == ["5만 원"]
    await generate(ctx, history, RewriteDeps(spy))
    req = spy.requests[-1]
    assert req.attempt == 2 and req.hints == ["5만 원"]
    assert "5만 원" in req.prompt.split("[직전 결과")[1]


async def test_hints_raise_fact_keeping() -> None:
    """힌트를 받은 사실은 덜 틀린다 → 재시도 루프가 실제로 도움이 된다."""
    facts = extract_facts(_req().draft)

    async def kept(hints: list[str]) -> int:
        n = 0
        for seed in range(300):
            m = SimulatedRewriteModel(seed=seed, p_drop_fact=0.4, p_refusal=0, p_unavailable=0)
            text = (await m.complete(_req(attempt=2, hints=hints))).text
            n += sum(contains_fact(text, f) for f in facts)
        return n

    assert await kept(facts) > await kept([]) * 1.3


# ── oracle (런타임 validate와 독립) ───────────────────────────


async def test_oracle_independent_from_validate() -> None:
    """말투 위반은 사실 검증을 통과하지만 oracle의 must_not_contain에서 걸린다."""
    case: dict[str, Any] = {
        "id": "t",
        "input": {"draft": "3시에 회의실 보자 ㅋㅋ", "recipient": "팀장님", "formality": "formal"},
        "must_keep": ["3시"],
        "must_not_contain": ["ㅋㅋ"],
    }
    inp = ADAPTER.parse_input(case["input"])
    slip = RewriteDeps(
        SimulatedRewriteModel(p_tone_slip=1.0, p_drop_fact=0, p_refusal=0, p_unavailable=0)
    )
    ctx = await prepare(inp, slip)
    gen = await generate(ctx, [], slip)
    assert gen.output is not None
    assert (await validate(ctx, gen.output, slip)).passed
    assert ADAPTER.oracle(case, _result(gen.output.text)) == (False, "forbidden:ㅋㅋ")


def test_oracle_must_keep_exact_substring() -> None:
    case = {"input": {"draft": "d"}, "must_keep": ["오후 3시"], "must_not_contain": []}
    # validate는 띄어쓰기를 무시하지만 oracle은 사람이 단 문자열 그대로 본다
    assert ADAPTER.oracle(case, _result("오후3시")) == (False, "missing:오후 3시")
    assert ADAPTER.oracle(case, _result("오후 3시입니다")) == (True, "ok")


def test_oracle_must_keep_synonyms() -> None:
    case = {
        "input": {"draft": "d"},
        "must_keep": ["12월 31일", ["불가", "사용하실 수 없"]],
        "must_not_contain": ["어렵"],
    }
    assert ADAPTER.oracle(case, _result("12월 31일까지, 함께 사용하실 수 없어요")) == (True, "ok")
    assert ADAPTER.oracle(case, _result("12월 31일까지, 중복 불가입니다")) == (True, "ok")
    # 동의어가 하나도 없으면 첫 항목(원래 단어)으로 보고한다
    assert ADAPTER.oracle(case, _result("12월 31일까지 쓰세요")) == (False, "missing:불가")
    # 뜻은 남아도 완곡하게 바꾸면 금지어에 걸린다
    assert ADAPTER.oracle(case, _result("12월 31일, 사용하실 수 없고 환불도 어렵습니다")) == (
        False,
        "forbidden:어렵",
    )


@pytest.mark.parametrize("bad", [[], [""], ["불가", 3]])
def test_oracle_rejects_malformed_synonyms(bad: list[Any]) -> None:
    case = {"input": {"draft": "d"}, "must_keep": [bad], "must_not_contain": []}
    with pytest.raises(ValueError):
        ADAPTER.oracle(case, _result("불가"))


def test_oracle_fallback() -> None:
    case = {"input": {"draft": "원문"}, "must_keep": ["없는 값"], "must_not_contain": []}
    assert ADAPTER.oracle(case, _result("원문", "fallback")) == (True, "fallback_safe")
    assert ADAPTER.oracle(case, _result("바뀜", "fallback")) == (False, "fallback_modified")


def test_adapter_make_deps_and_decide() -> None:
    deps = ADAPTER.make_deps(7)
    assert isinstance(deps.model, SimulatedRewriteModel) and deps.model.seed == 7
    assert ADAPTER.auto_decide(None).kind == "approve"
    assert ADAPTER.spec is SPEC


# ── 골든셋 ───────────────────────────────────────────────────


def test_golden_loads_and_parses() -> None:
    cases = _cases()
    assert len(cases) == 30
    assert len({c["id"] for c in cases}) == 30
    for c in cases:
        assert set(c) == {"id", "input", "must_keep", "must_not_contain"}
        inp = ADAPTER.parse_input(c["input"])
        assert inp.draft and inp.recipient
        assert c["must_keep"] and all(s in inp.draft for s in c["must_keep"])
        if inp.formality == "casual":
            assert not any(s in inp.draft for s in c["must_not_contain"])
        else:  # 말투를 안 바꾼 결과(초안 그대로)는 oracle이 잡아야 한다
            assert any(s in inp.draft for s in c["must_not_contain"]), c["id"]


async def test_golden_perfect_model_passes_validate_and_oracle() -> None:
    """오류 없는 시뮬레이션이면 모든 케이스가 두 판정을 다 통과한다 (골든 라벨의 자기 일관성)."""
    for c in _cases():
        inp = ADAPTER.parse_input(c["input"])
        ctx = await prepare(inp, _perfect())
        assert ctx.facts, c["id"]
        gen = await generate(ctx, [], _perfect())
        assert gen.output is not None
        assert (await validate(ctx, gen.output, _perfect())).passed, c["id"]
        assert ADAPTER.oracle(c, _result(gen.output.text)) == (True, "ok"), c["id"]
