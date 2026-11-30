"""harness.testing — scripted 와 assert_spec_contract."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import pytest

from harness import (
    ApprovalPolicy,
    AttemptRecord,
    Edit,
    GenOutcome,
    HarnessSpec,
    ModelUnavailable,
    Reject,
    Report,
)
from harness.testing import assert_spec_contract, scripted


@dataclass(frozen=True)
class Ctx:
    q: str
    facts: list[str]


@dataclass(frozen=True)
class Draft:
    text: str


async def prepare(inp: str, _deps: Any) -> Ctx:
    return Ctx(inp, ["a", "b"])


async def validate(_ctx: Ctx, out: Draft, _deps: Any) -> Report:
    return Report(out.text.startswith("ok"))


def fallback(ctx: Ctx, _h: list[AttemptRecord[Draft]]) -> Draft:
    return Draft(f"사람에게 넘김: {ctx.q}")


def good_spec(**kw: Any) -> HarnessSpec[str, Ctx, Draft, Any]:
    fields: dict[str, Any] = {
        "prepare": prepare,
        "generate": scripted([GenOutcome.ok(Draft("ok 답"))]),
        "validate": validate,
        "fallback": fallback,
        "serde_types": (Ctx, Draft, TupleCtx),
    }
    fields.update(kw)
    return HarnessSpec(name="good", **fields)


# ── scripted ─────────────────────────────────────────────────


async def test_scripted_sequence_and_exception() -> None:
    gen = scripted([GenOutcome.refusal("x"), ModelUnavailable("down")])
    assert (await gen(None, [], None)).outcome == "refusal"
    with pytest.raises(ModelUnavailable):
        await gen(None, [], None)
    assert gen.calls == 2
    with pytest.raises(AssertionError, match="다 썼는데"):
        await gen(None, [], None)


# ── assert_spec_contract: 통과 ───────────────────────────────


async def test_contract_passes_plain_spec() -> None:
    r = await assert_spec_contract(good_spec(), inp="질문", deps=None)
    assert r.status == "ok" and r.output == Draft("ok 답")


async def test_contract_passes_fallback_path() -> None:
    r = await assert_spec_contract(
        good_spec(generate=scripted([GenOutcome.unavailable()])), inp="질문", deps=None
    )
    assert r.status == "fallback"


async def test_contract_with_approval_resumes() -> None:
    spec = good_spec(
        approval=ApprovalPolicy(view=lambda _c, o: {"text": o.text}), persistence="sqlite"
    )
    r = await assert_spec_contract(spec, inp="질문", deps=None)
    assert r.status == "ok" and r.approved is True


@pytest.mark.parametrize(
    ("decision", "status"), [(Reject("no"), "fallback"), (Edit(Draft("ok 수정")), "ok")]
)
async def test_contract_with_custom_decision(decision: Any, status: str) -> None:
    spec = good_spec(approval=ApprovalPolicy(view=lambda _c, o: o.text), persistence="memory")
    r = await assert_spec_contract(spec, inp="q", deps=None, approve=decision)
    assert r.status == status


# ── assert_spec_contract: 위반 ───────────────────────────────


async def test_contract_rejects_bad_config() -> None:
    spec = good_spec(approval=ApprovalPolicy(view=lambda _c, o: o.text))  # persistence=none
    with pytest.raises(AssertionError, match="설정 조합"):
        await assert_spec_contract(spec, inp="q", deps=None)


async def test_contract_rejects_raising_fallback() -> None:
    def bad_fallback(ctx: Ctx, history: list[AttemptRecord[Draft]]) -> Draft:
        return Draft(history[-1].output.text)  # type: ignore[union-attr]  # 빈 기록에서 IndexError

    spec = good_spec(fallback=bad_fallback)
    with pytest.raises(AssertionError, match="fallback"):
        await assert_spec_contract(spec, inp="q", deps=None)


class _Opaque:
    """값 비교가 안 되는 객체 — 왕복 후 같지 않다."""


async def test_contract_rejects_unserializable_ctx() -> None:
    async def bad_prepare(inp: str, _deps: Any) -> Any:
        return {"q": inp, "client": _Opaque()}

    spec = good_spec(prepare=bad_prepare)
    with pytest.raises(AssertionError, match="ctx"):
        await assert_spec_contract(spec, inp="q", deps=None)


@dataclass(frozen=True)
class TupleCtx:
    tags: tuple[str, ...]


async def test_contract_flags_tuple_turning_into_list() -> None:
    async def tuple_prepare(_inp: str, _deps: Any) -> Any:
        return TupleCtx(("a",))

    spec = good_spec(prepare=tuple_prepare)
    with pytest.raises(AssertionError, match="직렬화 왕복"):
        await assert_spec_contract(spec, inp="q", deps=None)


async def test_contract_reports_run_exception() -> None:
    async def bad_validate_gen(_c: Any, _h: Any, _d: Any) -> GenOutcome[Draft]:
        raise RuntimeError("model client bug")

    spec = good_spec(generate=bad_validate_gen)
    with pytest.raises(AssertionError, match="실행 중 예외"):
        await assert_spec_contract(spec, inp="q", deps=None)


async def test_contract_flags_unregistered_type() -> None:
    """serde_types에 없는 사용자 타입은 엄격 모드에서 dict로 돌아온다 → 등록하라고 알려 준다."""
    spec = good_spec(serde_types=(Draft,))  # Ctx 빠짐
    with pytest.raises(AssertionError, match="serde_types"):
        await assert_spec_contract(spec, inp="q", deps=None)
