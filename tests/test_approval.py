"""InMemorySaver로 interrupt → resume (Approve·Edit·Reject·expire), commit 1회 확인."""

from __future__ import annotations

from typing import Any

import pytest

from harness import (
    ApprovalPolicy,
    Approve,
    AttemptRecord,
    Edit,
    GenOutcome,
    Harness,
    HarnessResult,
    HarnessSpec,
    Pending,
    Reject,
    Report,
)
from harness.testing import scripted


class Counters:
    def __init__(self) -> None:
        self.views = 0  # approve 노드 실행 횟수 (재개 시 다시 실행된다)
        self.commits: list[str] = []


async def prepare(inp: str, _deps: Any) -> dict[str, str]:
    return {"q": inp}


async def validate(_ctx: Any, out: str, _deps: Any) -> Report:
    return Report(True) if out.startswith("good") else Report(False, ("must start with good",))


def fallback(_ctx: Any, history: list[AttemptRecord[str]]) -> str:
    return "FALLBACK"


def make(
    outcomes: list[Any] | None = None,
    *,
    required: Any = None,
    **kw: Any,
) -> tuple[Harness[str, dict[str, str], str, Any], Counters]:
    c = Counters()

    def view(_ctx: Any, out: str) -> dict[str, str]:
        c.views += 1
        return {"draft": out}

    async def commit(_ctx: Any, out: str, key: str, _deps: Any) -> None:
        c.commits.append(f"{key}|{out}")

    policy = ApprovalPolicy(view=view) if required is None else ApprovalPolicy(view, required)
    spec: HarnessSpec[str, dict[str, str], str, Any] = HarnessSpec(
        name="appr",
        prepare=prepare,
        generate=scripted(outcomes or [GenOutcome.ok("good draft")]),
        validate=validate,
        fallback=fallback,
        commit=commit,
        approval=policy,
        persistence="memory",
        **kw,
    )
    return Harness(spec), c


async def pending(h: Harness[Any, Any, Any, Any], tid: str = "th") -> Pending:
    p = await h.run("hi", deps=None, thread_id=tid)
    assert isinstance(p, Pending), p
    return p


async def test_approve_commits_once_even_though_approve_reexecutes() -> None:
    h, c = make()
    p = await pending(h)
    assert p.thread_id == "th" and p.view == {"draft": "good draft"}
    assert c.views == 1 and c.commits == []

    r = await h.resume("th", Approve(), deps=None)
    assert isinstance(r, HarnessResult)
    assert (r.status, r.approved, r.committed, r.output) == ("ok", True, True, "good draft")
    assert c.views == 2  # 재개 시 approve 노드가 처음부터 다시 실행됨
    assert c.commits == ["th:1|good draft"]  # 그래도 commit은 한 번


async def test_generated_thread_id_when_not_given() -> None:
    h, c = make()
    p = await h.run("hi", deps=None)
    assert isinstance(p, Pending) and p.thread_id
    r = await h.resume(p.thread_id, Approve(), deps=None)
    assert isinstance(r, HarnessResult) and c.commits == [f"{p.thread_id}:1|good draft"]


async def test_edit_that_passes_finalizes() -> None:
    h, c = make()
    await pending(h)
    r = await h.resume("th", Edit("good edited"), deps=None)
    assert isinstance(r, HarnessResult)
    assert (r.status, r.output, r.edits, r.attempts, r.approved) == (
        "ok",
        "good edited",
        1,
        1,
        True,
    )
    assert [t.source for t in r.trace] == ["model", "human_edit"]
    assert r.trace[1].attempt == 1 and r.trace[1].passed is True
    assert c.commits == ["th:1|good edited"]


async def test_failed_edit_returns_to_approve_then_edit_passes() -> None:
    h, c = make(max_edits=2)
    await pending(h)
    p2 = await h.resume("th", Edit("bad edit"), deps=None)
    assert isinstance(p2, Pending) and p2.view == {"draft": "bad edit"}
    r = await h.resume("th", Edit("good again"), deps=None)
    assert isinstance(r, HarnessResult)
    assert (r.status, r.output, r.edits) == ("ok", "good again", 2)
    assert [t.passed for t in r.trace] == [True, False, True]
    assert r.trace[1].reasons == ("must start with good",)
    assert c.commits == ["th:1|good again"]


async def test_failed_edit_at_limit_goes_fallback() -> None:
    h, c = make(max_edits=1)
    await pending(h)
    r = await h.resume("th", Edit("bad edit"), deps=None)
    assert isinstance(r, HarnessResult)
    assert (r.status, r.fail_reason, r.edits, r.committed) == ("fallback", "edit_limit", 1, False)
    assert c.commits == []


async def test_approving_failed_edit_fails_closed() -> None:
    h, c = make(max_edits=2)
    await pending(h)
    await h.resume("th", Edit("bad edit"), deps=None)
    r = await h.resume("th", Approve(), deps=None)
    assert isinstance(r, HarnessResult)
    assert (r.status, r.fail_reason, r.approved) == ("fallback", "validation_failed", False)
    assert c.commits == []


async def test_edit_with_zero_max_edits_is_edit_limit() -> None:
    h, c = make(max_edits=0)
    await pending(h)
    r = await h.resume("th", Edit("good edited"), deps=None)
    assert isinstance(r, HarnessResult)
    assert (r.status, r.fail_reason, r.edits) == ("fallback", "edit_limit", 0)


async def test_reject() -> None:
    h, c = make()
    await pending(h)
    r = await h.resume("th", Reject("tone"), deps=None)
    assert isinstance(r, HarnessResult)
    assert (r.status, r.fail_reason, r.approved, r.output) == (
        "fallback",
        "rejected:tone",
        False,
        "FALLBACK",
    )
    assert c.commits == []


async def test_expire_is_timeout() -> None:
    h, c = make()
    await pending(h)
    r = await h.expire("th", deps=None)
    assert isinstance(r, HarnessResult)
    assert (r.status, r.fail_reason, r.approved) == ("fallback", "timeout", False)
    assert c.commits == []


async def test_resume_finished_thread_raises() -> None:
    h, _ = make()
    await pending(h)
    await h.resume("th", Approve(), deps=None)
    with pytest.raises(ValueError):
        await h.resume("th", Approve(), deps=None)


async def test_resume_rejects_non_decision() -> None:
    h, _ = make()
    await pending(h)
    with pytest.raises(TypeError):
        await h.resume("th", "yes", deps=None)  # type: ignore[arg-type]


async def test_approval_not_required_skips_interrupt() -> None:
    h, c = make(required=lambda _ctx, _out: False)
    r = await h.run("hi", deps=None, thread_id="th")
    assert isinstance(r, HarnessResult)
    assert (r.status, r.approved, r.committed) == ("ok", None, True)
    assert c.views == 0


async def test_failed_generation_never_reaches_approval() -> None:
    h, c = make([GenOutcome.ok("bad"), GenOutcome.ok("bad")])
    r = await h.run("hi", deps=None, thread_id="th")
    assert isinstance(r, HarnessResult) and r.status == "fallback" and c.views == 0


async def test_retry_then_approve_uses_attempt_in_key() -> None:
    h, c = make([GenOutcome.ok("bad"), GenOutcome.ok("good 2")])
    await pending(h)
    await h.resume("th", Approve(), deps=None)
    assert c.commits == ["th:2|good 2"]
