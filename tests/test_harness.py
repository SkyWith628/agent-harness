"""가짜 모델로 경로별 그래프 테스트 (승인 없는 경로)."""

from __future__ import annotations

import dataclasses
from typing import Any

import pytest

from harness import (
    AttemptRecord,
    GenOutcome,
    Harness,
    HarnessResult,
    HarnessSpec,
    ModelUnavailable,
    Report,
)
from harness.testing import Scripted, scripted


async def prepare(inp: str, _deps: Any) -> dict[str, str]:
    return {"q": inp}


async def validate_good(_ctx: Any, out: str, _deps: Any) -> Report:
    return Report(True) if out == "good" else Report(False, ("not good",))


def fallback(_ctx: Any, history: list[AttemptRecord[str]]) -> str:
    return f"FALLBACK({len(history)})"


def make_spec(gen: Scripted[str], **kw: Any) -> HarnessSpec[str, dict[str, str], str, Any]:
    return HarnessSpec(
        name="t",
        prepare=prepare,
        generate=gen,
        validate=validate_good,
        fallback=fallback,
        **kw,
    )


async def run(spec: HarnessSpec[Any, Any, Any, Any]) -> HarnessResult[Any]:
    out = await Harness(spec).run("hi", deps=None)
    assert isinstance(out, HarnessResult)
    return out


async def test_pass_first_try() -> None:
    gen = scripted([GenOutcome.ok("good", tokens=7)])
    r = await run(make_spec(gen))
    assert (r.status, r.output, r.attempts, r.fail_reason) == ("ok", "good", 1, None)
    assert r.approved is None and r.committed is False
    assert r.tokens == 7 and len(r.trace) == 1 and r.trace[0].passed is True
    assert gen.calls == 1


async def test_fail_then_pass() -> None:
    gen = scripted([GenOutcome.ok("bad", tokens=3), GenOutcome.ok("good", tokens=4)])
    r = await run(make_spec(gen))
    assert (r.status, r.output, r.attempts) == ("ok", "good", 2)
    assert [t.passed for t in r.trace] == [False, True]
    assert r.trace[0].reasons == ("not good",)
    assert r.tokens == 7
    assert gen.histories == [0, 1]  # 재생성 때 직전 기록을 받는다


async def test_fail_exhausted_goes_fallback() -> None:
    gen = scripted([GenOutcome.ok("bad"), GenOutcome.ok("bad")])
    r = await run(make_spec(gen))
    assert (r.status, r.output, r.fail_reason, r.attempts) == (
        "fallback",
        "FALLBACK(2)",
        "validation_failed",
        2,
    )


async def test_refusal_twice_goes_fallback() -> None:
    gen = scripted([GenOutcome.refusal("policy"), GenOutcome.refusal("policy")])
    r = await run(make_spec(gen))
    assert (r.status, r.fail_reason, r.attempts) == ("fallback", "refusal", 2)
    assert [t.outcome for t in r.trace] == ["refusal", "refusal"]
    assert all(t.passed is None for t in r.trace)


async def test_refusal_then_pass() -> None:
    gen = scripted([GenOutcome.refusal(), GenOutcome.ok("good")])
    r = await run(make_spec(gen))
    assert (r.status, r.attempts) == ("ok", 2)


@pytest.mark.parametrize("item", [ModelUnavailable("down"), GenOutcome.unavailable("down")])
async def test_unavailable_no_retry(item: Any) -> None:
    gen = scripted([item, GenOutcome.ok("good")])
    r = await run(make_spec(gen, max_attempts=3))
    assert (r.status, r.fail_reason, r.attempts) == ("fallback", "unavailable", 1)
    assert gen.calls == 1
    assert r.trace[0].outcome == "unavailable" and r.trace[0].reasons == ("down",)


async def test_validator_exception_fails_closed() -> None:
    async def boom(_ctx: Any, _out: str, _deps: Any) -> Report:
        raise RuntimeError("validator bug")

    gen = scripted([GenOutcome.ok("good"), GenOutcome.ok("good")])
    spec = dataclasses.replace(make_spec(gen, max_attempts=2), validate=boom)
    r = await run(spec)
    assert (r.status, r.fail_reason, r.attempts) == ("fallback", "validator_error", 1)
    assert gen.calls == 1  # 재시도 없음
    assert r.trace[0].passed is False


async def test_deps_go_through_runtime_context() -> None:
    seen: list[Any] = []

    class Client:  # 직렬화 안 되는 의존성
        def __init__(self) -> None:
            self.handle = object()

    async def gen(_ctx: Any, _h: Any, deps: Client) -> GenOutcome[str]:
        seen.append(deps)
        return GenOutcome.ok("good")

    client = Client()
    spec = HarnessSpec(
        name="t", prepare=prepare, generate=gen, validate=validate_good, fallback=fallback
    )
    r = await Harness(spec).run("hi", deps=client)
    assert isinstance(r, HarnessResult) and r.status == "ok"
    assert seen == [client]


async def test_memory_persistence_keeps_deps_out_of_state() -> None:
    class Client:
        pass

    gen = scripted([GenOutcome.ok("good")])
    h = Harness(make_spec(gen, persistence="memory"))
    r = await h.run("hi", deps=Client(), thread_id="t1")
    assert isinstance(r, HarnessResult) and r.status == "ok"
    snap = await h._graph.aget_state({"configurable": {"thread_id": "t1"}})
    assert not any(isinstance(v, Client) for v in snap.values.values())


async def test_commit_without_approval_uses_key() -> None:
    keys: list[str] = []

    async def commit(_ctx: Any, out: str, key: str, _deps: Any) -> None:
        keys.append(f"{key}|{out}")

    gen = scripted([GenOutcome.ok("bad"), GenOutcome.ok("good")])
    h = Harness(make_spec(gen, commit=commit, persistence="memory"))
    r = await h.run("hi", deps=None, thread_id="th")
    assert isinstance(r, HarnessResult) and r.committed is True
    assert keys == ["th:2|good"]


async def test_fallback_does_not_commit() -> None:
    keys: list[str] = []

    async def commit(_ctx: Any, _out: str, key: str, _deps: Any) -> None:
        keys.append(key)

    r = await run(make_spec(scripted([GenOutcome.unavailable()]), commit=commit))
    assert r.status == "fallback" and r.committed is False and keys == []


async def test_redact_replaces_output_in_trace() -> None:
    gen = scripted([GenOutcome.ok("bad"), GenOutcome.ok("good")])
    r = await run(make_spec(gen, redact=lambda o: {"len": len(o)}))
    assert [t.output for t in r.trace] == [{"len": 3}, {"len": 4}]
    assert r.output == "good"  # 결과 본문은 그대로


@pytest.mark.parametrize("tracing", ["off", "on"])
async def test_tracing_modes_run(tracing: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    import langsmith

    calls: list[Any] = []
    real = langsmith.tracing_context

    def spy(**kw: Any) -> Any:
        calls.append(kw)
        return real(**kw)

    monkeypatch.setattr(langsmith, "tracing_context", spy)
    r = await run(make_spec(scripted([GenOutcome.ok("good")]), tracing=tracing))
    assert r.status == "ok"
    if tracing == "off":
        assert calls == [{"enabled": False}]
    else:
        assert calls == []


async def test_tracing_off_disables_langsmith_inside_run() -> None:
    from langsmith.run_helpers import get_tracing_context

    seen: list[Any] = []

    async def gen(_ctx: Any, _h: Any, _d: Any) -> GenOutcome[str]:
        seen.append(get_tracing_context()["enabled"])
        return GenOutcome.ok("good")

    spec = HarnessSpec(
        name="t", prepare=prepare, generate=gen, validate=validate_good, fallback=fallback
    )
    await Harness(spec).run("hi", deps=None)
    assert seen == [False]


async def test_none_persistence_ignores_thread_id() -> None:
    keys: list[str] = []

    async def commit(_ctx: Any, _out: str, key: str, _deps: Any) -> None:
        keys.append(key)

    h = Harness(make_spec(scripted([GenOutcome.ok("good")]), commit=commit))
    await h.run("hi", deps=None, thread_id="given")
    assert len(keys) == 1 and not keys[0].startswith("given:") and keys[0].endswith(":1")


async def test_run_rejects_reused_thread_id() -> None:
    """같은 thread_id로 run을 다시 부르면 다른 멱등 키로 commit이 중복될 수 있어 거부한다."""
    from harness import GenOutcome, HarnessSpec, Report

    keys: list[str] = []

    async def prepare(inp: str, deps: None) -> str:
        return inp

    async def generate(ctx: str, history: list[Any], deps: None) -> GenOutcome[str]:
        return GenOutcome.ok(ctx.upper())

    async def validate(ctx: str, out: str, deps: None) -> Report:
        return Report(True)

    async def commit(ctx: str, out: str, key: str, deps: None) -> None:
        keys.append(key)

    spec: HarnessSpec[str, str, str, None] = HarnessSpec(
        name="reuse",
        prepare=prepare,
        generate=generate,
        validate=validate,
        fallback=lambda ctx, h: ctx,
        commit=commit,
        persistence="memory",
    )
    h = Harness(spec)
    await h.run("a", deps=None, thread_id="T")
    with pytest.raises(ValueError, match="이미 사용한 thread_id"):
        await h.run("a", deps=None, thread_id="T")
    assert keys == ["T:1"]
