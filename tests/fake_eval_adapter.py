"""평가 러너 테스트용 가짜 어댑터·가짜 Harness. 네트워크·LangGraph 실행 없음.

FakeHarness는 진짜 Harness의 공개 메서드(run/resume)만 흉내 낸다: prepare → (generate → validate)를
max_attempts까지 반복 → 실패면 fallback, 통과 + 승인 있으면 Pending.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import Any

from harness.spec import (
    ApprovalPolicy,
    Approve,
    AttemptRecord,
    Decision,
    GenOutcome,
    HarnessResult,
    HarnessSpec,
    Pending,
    Report,
    RunOutcome,
)


@dataclass
class FakeDeps:
    seed: int
    calls: list[str] = field(default_factory=list)


async def _prepare(inp: dict[str, Any], deps: FakeDeps) -> dict[str, Any]:
    deps.calls.append("prepare")
    if inp.get("boom"):
        raise RuntimeError("가짜 장애")
    return dict(inp)


async def _generate(
    ctx: dict[str, Any], trace: list[AttemptRecord[str]], deps: FakeDeps
) -> GenOutcome[str]:
    # 처음 bad_first번은 나쁜 초안, 그다음은 좋은 답. tokens는 seed에 결정적으로 묶인다.
    deps.calls.append("generate")
    attempt = len(trace) + 1
    out = "draft" if attempt <= int(ctx.get("bad_first", 0)) else "good"
    return GenOutcome.ok(out, tokens=10 + deps.seed % 7)


async def _validate(ctx: dict[str, Any], out: str, deps: FakeDeps) -> Report:
    deps.calls.append("validate")
    # 일부러 oracle과 다른 기준: "lenient"면 런타임 검증기는 무엇이든 통과시킨다.
    if ctx.get("lenient"):
        return Report(True)
    return Report(out == "good", () if out == "good" else ("not_good",))


def _fallback(ctx: dict[str, Any], trace: list[AttemptRecord[str]]) -> str:
    return "FALLBACK"


SPEC: HarnessSpec[dict[str, Any], dict[str, Any], str, FakeDeps] = HarnessSpec(
    name="fake",
    prepare=_prepare,
    generate=_generate,
    validate=_validate,
    fallback=_fallback,
    max_attempts=2,
)

APPROVAL_SPEC = replace(
    SPEC,
    name="fake_approval",
    approval=ApprovalPolicy(view=lambda ctx, out: {"preview": out}),
    persistence="sqlite",
)


class FakeAdapter:
    def __init__(self, spec: HarnessSpec[Any, Any, Any, Any] = SPEC) -> None:
        self._spec = spec
        self.seeds: list[int] = []
        self.views: list[Any] = []
        self.oracle_calls = 0

    @property
    def spec(self) -> HarnessSpec[Any, Any, Any, Any]:
        return self._spec

    def make_deps(self, seed: int) -> FakeDeps:
        self.seeds.append(seed)
        return FakeDeps(seed)

    def parse_input(self, raw: dict[str, Any]) -> dict[str, Any]:
        return dict(raw)

    def oracle(self, case: dict[str, Any], result: HarnessResult[Any]) -> tuple[bool, str]:
        self.oracle_calls += 1
        expected = case.get("expected", "good")
        if result.output == expected:
            return True, "match"
        return False, f"expected {expected!r}, got {result.output!r}"

    def auto_decide(self, view: Any) -> Decision:
        self.views.append(view)
        return Approve()


ADAPTER = FakeAdapter()


class FakeHarness:
    """Harness(spec) 대역. 만들어진 인스턴스를 클래스 변수에 남겨 테스트가 spec을 확인한다."""

    instances: list[FakeHarness] = []

    def __init__(self, spec: HarnessSpec[Any, Any, Any, Any]) -> None:
        self.spec = spec
        self.pending: dict[str, tuple[HarnessResult[Any], Any]] = {}
        FakeHarness.instances.append(self)

    async def run(self, inp: Any, *, deps: Any, thread_id: str | None = None) -> RunOutcome:
        s = self.spec
        ctx = await s.prepare(inp, deps)
        trace: list[AttemptRecord[Any]] = []
        tokens = 0
        for attempt in range(1, s.max_attempts + 1):
            gen = await s.generate(ctx, trace, deps)
            tokens += gen.tokens
            rep = await s.validate(ctx, gen.output, deps)
            trace.append(
                AttemptRecord(attempt, "model", "output", gen.output, rep.passed, rep.reasons, 1.0)
            )
            if rep.passed:
                result: HarnessResult[Any] = HarnessResult(
                    "ok", gen.output, attempt, 0, None, None, False, tuple(trace), 5.0, tokens
                )
                if s.approval is not None:
                    assert thread_id is not None
                    self.pending[thread_id] = (result, deps)
                    return Pending(thread_id, s.approval.view(ctx, gen.output))
                return result
        out = s.fallback(ctx, trace)
        return HarnessResult(
            "fallback",
            out,
            s.max_attempts,
            0,
            "validation_failed",
            None,
            False,
            tuple(trace),
            5.0,
            tokens,
        )

    async def resume(self, thread_id: str, decision: Decision, *, deps: Any) -> RunOutcome:
        result, _ = self.pending.pop(thread_id)
        assert isinstance(decision, Approve)
        return replace(result, approved=True, committed=True)
