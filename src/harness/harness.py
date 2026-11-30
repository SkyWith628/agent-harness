"""공개 실행 API. 시그니처는 공용 계약이고 구현은 core 담당 (docs/design.md §3·§4)."""

from __future__ import annotations

from typing import Any

from langgraph.checkpoint.base import BaseCheckpointSaver

from harness.spec import Decision, HarnessSpec, RunOutcome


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
        raise NotImplementedError

    @property
    def spec(self) -> HarnessSpec[I, C, O, D]:
        raise NotImplementedError

    @property
    def recursion_limit(self) -> int:
        raise NotImplementedError

    async def run(self, inp: I, *, deps: D, thread_id: str | None = None) -> RunOutcome:
        """끝나면 HarnessResult, 승인 대기면 Pending. 저장 없는 spec은 thread_id를 무시한다."""
        raise NotImplementedError

    async def resume(self, thread_id: str, decision: Decision, *, deps: D) -> RunOutcome:
        raise NotImplementedError

    async def expire(self, thread_id: str, *, deps: D) -> RunOutcome:
        """방치된 승인 대기를 Reject("timeout")으로 끝낸다."""
        raise NotImplementedError
