"""공개 실행 API. 시그니처는 공용 계약이고 구현은 core 담당 (docs/design.md §3·§4)."""

from __future__ import annotations

import contextlib
import dataclasses
import uuid
from collections.abc import Iterator
from typing import Any

import langsmith
from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph.state import CompiledStateGraph
from langgraph.types import Command

from harness import approval as approval_mod
from harness import serde as serde_mod
from harness.graph import HarnessContext, build_graph, initial_state, recursion_limit
from harness.spec import (
    ConfigError,
    Decision,
    HarnessResult,
    HarnessSpec,
    Pending,
    Reject,
    RunOutcome,
)


def check_config(
    spec: HarnessSpec[Any, Any, Any, Any],
    checkpointer: BaseCheckpointSaver[Any] | None,
) -> None:
    """잘못된 조합을 build 시점에 거부한다 (docs/design.md §4.2)."""
    if spec.max_attempts < 1:
        raise ConfigError(f"max_attempts는 1 이상이어야 한다: {spec.max_attempts}")
    if spec.max_edits < 0:
        raise ConfigError(f"max_edits는 0 이상이어야 한다: {spec.max_edits}")
    if spec.approval is not None and spec.persistence == "none":
        raise ConfigError(
            "approval이 있으면 persistence가 'none'일 수 없다 "
            "(interrupt는 checkpointer + thread_id가 있어야 재개된다)"
        )
    if spec.persistence in ("sqlite", "postgres") and checkpointer is None:
        raise ConfigError(f"persistence={spec.persistence!r}면 checkpointer를 넘겨야 한다")


class Harness[I, C, O, D]:
    """spec 하나로 그래프를 만들고 실행한다.

    - persistence="memory"면 InMemorySaver를 내부에서 만든다. "sqlite"/"postgres"는 checkpointer를
      넘겨야 하고, 없으면 ConfigError.
    - approval이 있는데 persistence="none"이면 ConfigError.
    - tracing="off"면 실행 구간을 langsmith.tracing_context(enabled=False)로 감싼다.
    - recursion_limit은 max_attempts·max_edits로 계산한다.
    """

    def __init__(
        self,
        spec: HarnessSpec[I, C, O, D],
        *,
        checkpointer: BaseCheckpointSaver[Any] | None = None,
    ) -> None:
        check_config(spec, checkpointer)
        self._spec = spec
        saver: BaseCheckpointSaver[Any] | None
        if spec.persistence == "none":
            saver = None  # 저장 없음: 넘겨받은 checkpointer도 쓰지 않는다 (개인정보 모드)
        elif spec.persistence == "memory" and checkpointer is None:
            saver = InMemorySaver(serde=serde_mod.make_serde(spec))
        else:
            assert checkpointer is not None  # check_config가 보장
            saver = serde_mod.apply(checkpointer, spec)
        self._checkpointer = saver
        self._recursion_limit = recursion_limit(spec.max_attempts, spec.max_edits)
        self._graph: CompiledStateGraph[Any, Any, Any, Any] = build_graph(spec, checkpointer=saver)

    @property
    def spec(self) -> HarnessSpec[I, C, O, D]:
        return self._spec

    @property
    def recursion_limit(self) -> int:
        return self._recursion_limit

    # ── 내부 ─────────────────────────────────────────────────

    @contextlib.contextmanager
    def _tracing(self) -> Iterator[None]:
        if self._spec.tracing == "off":
            with langsmith.tracing_context(enabled=False):
                yield
        else:
            yield

    def _config(self, thread_id: str) -> RunnableConfig:
        return {"configurable": {"thread_id": thread_id}, "recursion_limit": self.recursion_limit}

    async def _invoke(self, payload: Any, thread_id: str, deps: D) -> RunOutcome:
        with self._tracing():
            out = await self._graph.ainvoke(
                payload,
                self._config(thread_id),
                context=HarnessContext(deps),
            )
        interrupts = out.get("__interrupt__") if isinstance(out, dict) else None
        if interrupts:
            return Pending(thread_id=thread_id, view=interrupts[0].value)
        return _to_result(out)

    # ── 공개 ─────────────────────────────────────────────────

    async def run(self, inp: I, *, deps: D, thread_id: str | None = None) -> RunOutcome:
        """끝나면 HarnessResult, 승인 대기면 Pending. 저장 없는 spec은 thread_id를 무시한다.

        이미 체크포인트가 있는 thread_id는 거부한다(ValueError). 같은 스레드를 처음부터 다시 돌리면
        attempts가 0부터 다시 세어져 다른 멱등 키로 commit이 한 번 더 나갈 수 있기 때문이다.
        승인 대기 중인 스레드는 resume/expire로 이어 간다.
        """
        if self._checkpointer is None or thread_id is None:
            thread_id = uuid.uuid4().hex
        else:
            snapshot = await self._graph.aget_state(self._config(thread_id))
            if snapshot.values:
                raise ValueError(f"이미 사용한 thread_id다 (재개는 resume/expire): {thread_id}")
        state = initial_state(
            inp,
            thread_id=thread_id,
            max_attempts=self._spec.max_attempts,
            max_edits=self._spec.max_edits,
        )
        return await self._invoke(state, thread_id, deps)

    async def resume(self, thread_id: str, decision: Decision, *, deps: D) -> RunOutcome:
        return await self._resume(thread_id, approval_mod.make_payload(decision), deps)

    async def expire(self, thread_id: str, *, deps: D) -> RunOutcome:
        """방치된 승인 대기를 Reject("timeout")으로 끝낸다."""
        payload = approval_mod.make_payload(
            Reject(approval_mod.TIMEOUT_REASON),
            timeout=True,
        )
        return await self._resume(thread_id, payload, deps)

    async def retry_commit(self, thread_id: str, *, deps: D) -> RunOutcome:
        """commit에서 예외가 나 finalize에 멈춘 스레드를 다시 commit한다.

        멱등 키는 `{thread_id}:{attempts}`로 처음과 같다. 그래서 첫 시도가 실제로는 나갔는데
        예외만 났더라도, 키로 중복 제거하는 commit이면 두 번 나가지 않는다.
        저장 없는 spec은 상태가 남지 않아 재시도할 수 없다(ConfigError).
        그 경우 commit 예외는 run/resume 호출자에게 그대로 간다.
        """
        if self._checkpointer is None:
            raise ConfigError("persistence='none'인 spec은 commit을 재시도할 수 없다")
        snapshot = await self._graph.aget_state(self._config(thread_id))
        if tuple(snapshot.next) != ("finalize",) or snapshot.interrupts:
            raise ValueError(f"commit 재시도 대상이 아니다 (finalize에 멈춘 스레드만): {thread_id}")
        return await self._invoke(None, thread_id, deps)

    async def _resume(
        self, thread_id: str, payload: approval_mod.ResumePayload, deps: D
    ) -> RunOutcome:
        if self._checkpointer is None:
            raise ConfigError("persistence='none'인 spec은 재개할 수 없다")
        snapshot = await self._graph.aget_state(self._config(thread_id))
        if not snapshot.interrupts:
            raise ValueError(f"승인 대기 중인 스레드가 아니다: {thread_id}")
        return await self._invoke(Command(resume=payload), thread_id, deps)


def _to_result(state: dict[str, Any]) -> HarnessResult[Any]:
    # 체크포인터(msgpack)는 tuple을 list로 되돌려 준다 → 계약 타입(tuple)으로 맞춘다
    trace = tuple(
        dataclasses.replace(r, reasons=tuple(r.reasons)) for r in (state.get("trace") or ())
    )
    status = state.get("status")
    if status not in ("ok", "fallback"):
        raise RuntimeError(f"그래프가 종료 상태 없이 끝났다: status={status!r}")
    decision_kind = state.get("decision_kind")
    approved: bool | None = None if decision_kind is None else status == "ok"
    return HarnessResult(
        status=status,
        output=state.get("final"),
        attempts=int(state.get("attempts", 0)),
        edits=int(state.get("edits", 0)),
        fail_reason=state.get("fail_reason"),
        approved=approved,
        committed=bool(state.get("committed", False)),
        trace=trace,
        latency_ms=sum(r.latency_ms for r in trace),
        tokens=sum(r.tokens for r in trace),
    )
