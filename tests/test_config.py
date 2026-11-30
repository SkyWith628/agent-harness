"""ConfigError 조합 테스트와 recursion_limit 최악 경로."""

from __future__ import annotations

from typing import Any

import pytest
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.errors import GraphRecursionError

from harness import (
    ApprovalPolicy,
    AttemptRecord,
    ConfigError,
    Edit,
    GenOutcome,
    Harness,
    HarnessResult,
    HarnessSpec,
    Pending,
    Report,
)
from harness.graph import HarnessContext, initial_state, recursion_limit, worst_case_steps
from harness.testing import scripted


async def prepare(inp: str, _deps: Any) -> str:
    return inp


async def validate(_ctx: Any, out: str, _deps: Any) -> Report:
    return Report(out == "good")


def fallback(_ctx: Any, _h: list[AttemptRecord[str]]) -> str:
    return "FB"


def spec(**kw: Any) -> HarnessSpec[str, str, str, Any]:
    kw.setdefault("generate", scripted([GenOutcome.ok("good")]))
    return HarnessSpec(name="c", prepare=prepare, validate=validate, fallback=fallback, **kw)


POLICY: ApprovalPolicy[str, str] = ApprovalPolicy(view=lambda _c, o: o)


@pytest.mark.parametrize(
    "kw",
    [
        {"approval": POLICY},  # persistence 기본값 none
        {"approval": POLICY, "persistence": "none"},
        {"persistence": "sqlite"},
        {"persistence": "postgres"},
        {"approval": POLICY, "persistence": "sqlite"},
        {"max_attempts": 0},
        {"max_attempts": -1},
        {"max_edits": -1},
    ],
)
def test_config_error(kw: dict[str, Any]) -> None:
    with pytest.raises(ConfigError):
        Harness(spec(**kw))


@pytest.mark.parametrize(
    ("kw", "with_saver"),
    [
        ({}, False),
        ({"persistence": "memory"}, False),
        ({"approval": POLICY, "persistence": "memory"}, False),
        ({"approval": POLICY, "persistence": "sqlite"}, True),
        ({"persistence": "postgres"}, True),
        ({"max_attempts": 1, "max_edits": 0}, False),
    ],
)
def test_config_ok(kw: dict[str, Any], with_saver: bool) -> None:
    saver = InMemorySaver() if with_saver else None
    Harness(spec(**kw), checkpointer=saver)


def test_config_error_is_value_error() -> None:
    assert issubclass(ConfigError, ValueError)


async def test_sqlite_checkpointer_roundtrip(tmp_path: Any) -> None:
    from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

    async with AsyncSqliteSaver.from_conn_string(str(tmp_path / "cp.db")) as saver:
        h = Harness(spec(approval=POLICY, persistence="sqlite"), checkpointer=saver)
        p = await h.run("hi", deps=None, thread_id="s1")
        assert isinstance(p, Pending) and p.view == "good"
        r = await h.resume("s1", Edit("good"), deps=None)
        assert isinstance(r, HarnessResult) and r.status == "ok" and r.edits == 1


# ── recursion_limit ──────────────────────────────────────────


def test_recursion_limit_formula() -> None:
    h = Harness(spec(max_attempts=3, max_edits=2, approval=POLICY, persistence="memory"))
    assert h.recursion_limit == recursion_limit(3, 2) == 2 + 2 * 3 + 2 * (2 + 1) + 4
    assert worst_case_steps(3, 2) < h.recursion_limit


@pytest.mark.parametrize(("a", "e"), [(1, 0), (2, 2), (3, 3), (5, 1)])
async def test_worst_path_with_approval_stays_under_limit(a: int, e: int) -> None:
    """모델 시도 전부 소진(마지막만 통과) → 승인 → 수정 e번 모두 검증 실패 → fallback.

    노드 실행 수를 재개 구간까지 전부 더해도 worst_case_steps와 같고 recursion_limit보다 작다.
    """
    outcomes = [GenOutcome.ok("bad")] * (a - 1) + [GenOutcome.ok("good")]
    h = Harness(
        spec(
            generate=scripted(outcomes),
            approval=POLICY,
            persistence="memory",
            max_attempts=a,
            max_edits=e,
        )
    )
    cfg: Any = {"configurable": {"thread_id": "w"}, "recursion_limit": h.recursion_limit}
    ctx = HarnessContext(None)
    steps = 0
    from langgraph.types import Command

    from harness.approval import make_payload

    payload: Any = initial_state("hi", thread_id="w", max_attempts=a, max_edits=e)
    for _ in range(1 + max(e, 1)):  # 첫 실행 + 재개(수정) max(e, 1)번
        async for chunk in h._graph.astream(payload, cfg, context=ctx, stream_mode="updates"):
            steps += sum(1 for k in chunk if k != "__interrupt__")
        payload = Command(resume=make_payload(Edit("bad")))
    snap = await h._graph.aget_state(cfg)
    assert not snap.next and snap.values["status"] == "fallback"
    expected_reason = "edit_limit"
    assert snap.values["fail_reason"] == expected_reason
    assert steps == worst_case_steps(a, e)
    assert steps < h.recursion_limit


@pytest.mark.parametrize("a", [1, 2, 4])
async def test_worst_path_without_approval_and_limit_is_tight(a: int) -> None:
    """승인 없는 최악 경로(전부 검증 실패)는 노드 1 + 2a + 1개. LangGraph는 노드 실행 수보다
    한도가 1 이상 커야 끝까지 돈다(한도 == 노드 수면 GraphRecursionError) — 스텝 계산이
    superstep과 맞는다는 확인."""
    h = Harness(spec(generate=scripted([GenOutcome.ok("bad")] * a), max_attempts=a))
    steps = 2 + 2 * a
    assert steps <= worst_case_steps(a, 0) < h.recursion_limit

    state = initial_state("hi", thread_id="x", max_attempts=a, max_edits=2)
    out = await h._graph.ainvoke(
        state, {"recursion_limit": steps + 1}, context=HarnessContext(None)
    )
    assert out["status"] == "fallback"

    h2 = Harness(spec(generate=scripted([GenOutcome.ok("bad")] * a), max_attempts=a))
    with pytest.raises(GraphRecursionError):
        await h2._graph.ainvoke(state, {"recursion_limit": steps}, context=HarnessContext(None))
