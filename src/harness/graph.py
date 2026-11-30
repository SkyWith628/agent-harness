"""spec → LangGraph StateGraph (docs/design.md §2·§4).

START → prepare → generate → validate → [approve] → finalize → END, 그리고 fallback → END.

- state(HarnessState)에는 직렬화되는 값만 둔다. deps는 `context_schema=HarnessContext`로
  `Runtime.context.deps`에 실려 오고 체크포인트에 저장되지 않는다.
- spec의 함수는 노드 클로저가 들고 있다(코드이지 state가 아니다).
- 부수효과(commit)는 finalize 한 곳. approve는 interrupt만 부르고 state 갱신분만 돌려준다.
"""

from __future__ import annotations

import dataclasses
import time
from dataclasses import dataclass
from typing import Any, TypedDict

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.runtime import Runtime
from langgraph.types import interrupt

from harness import approval as approval_mod
from harness import routes
from harness.spec import AttemptRecord, Edit, GenOutcome, HarnessSpec, ModelUnavailable


@dataclass(frozen=True)
class HarnessContext:
    """Runtime.context. deps를 한 번 감싸서 LangGraph의 dict → schema 강제 변환을 피한다."""

    deps: Any


class HarnessState(TypedDict, total=False):
    # 입력 (run()이 채움)
    inp: Any
    thread_id: str
    max_attempts: int
    max_edits: int
    # prepare
    ctx: Any
    # 현재 후보와 판단 재료 (갈림길이 읽는다)
    attempts: int
    edits: int
    outcome: str | None  # 마지막 생성의 Outcome
    output: Any  # 현재 후보 (검증 대상)
    source: str  # "model" | "human_edit"
    passed: bool | None
    reasons: tuple[str, ...]
    needs_approval: bool
    decision_kind: str | None  # "approve" | "reject" | "edit" | None(승인 단계 안 거침)
    fail_reason: str | None
    trace: list[AttemptRecord[Any]]
    # 종료
    status: str | None  # "ok" | "fallback"
    final: Any
    committed: bool


def initial_state(inp: Any, *, thread_id: str, max_attempts: int, max_edits: int) -> HarnessState:
    return {
        "inp": inp,
        "thread_id": thread_id,
        "max_attempts": max_attempts,
        "max_edits": max_edits,
        "ctx": None,
        "attempts": 0,
        "edits": 0,
        "outcome": None,
        "output": None,
        "source": "model",
        "passed": None,
        "reasons": (),
        "needs_approval": False,
        "decision_kind": None,
        "fail_reason": None,
        "trace": [],
        "status": None,
        "final": None,
        "committed": False,
    }


def idempotency_key(thread_id: str, attempts: int) -> str:
    """commit 멱등 키 `{thread_id}:{attempt}` (docs/decisions.md)."""
    return f"{thread_id}:{attempts}"


def _ms(start: float) -> float:
    return (time.perf_counter() - start) * 1000.0


def build_graph(
    spec: HarnessSpec[Any, Any, Any, Any],
    *,
    checkpointer: BaseCheckpointSaver[Any] | None = None,
) -> CompiledStateGraph[Any, Any, Any, Any]:
    """조합 검사는 Harness가 먼저 한다. 여기서는 그래프만 조립한다."""

    def _trace_output(out: Any) -> Any:
        return spec.redact(out) if spec.redact is not None else out

    async def prepare(state: HarnessState, runtime: Runtime[HarnessContext]) -> dict[str, Any]:
        ctx = await spec.prepare(state["inp"], runtime.context.deps)
        return {"ctx": ctx}

    async def generate(state: HarnessState, runtime: Runtime[HarnessContext]) -> dict[str, Any]:
        attempt = state["attempts"] + 1
        history = list(state["trace"])
        start = time.perf_counter()
        try:
            gen: GenOutcome[Any] = await spec.generate(state["ctx"], history, runtime.context.deps)
        except ModelUnavailable as exc:
            gen = GenOutcome.unavailable(str(exc))
        latency = _ms(start)
        out = gen.output if gen.outcome == "output" else None
        record: AttemptRecord[Any] = AttemptRecord(
            attempt=attempt,
            source="model",
            outcome=gen.outcome,
            output=_trace_output(out) if gen.outcome == "output" else None,
            passed=None,
            reasons=(gen.detail,) if gen.detail else (),
            latency_ms=latency,
            tokens=gen.tokens,
        )
        return {
            "attempts": attempt,
            "outcome": gen.outcome,
            "output": out,
            "source": "model",
            "passed": None,
            "reasons": (),
            "needs_approval": False,
            "trace": [*history, record],
        }

    async def validate(state: HarnessState, runtime: Runtime[HarnessContext]) -> dict[str, Any]:
        out = state["output"]
        start = time.perf_counter()
        update: dict[str, Any] = {}
        try:
            report = await spec.validate(state["ctx"], out, runtime.context.deps)
            passed, reasons = bool(report.passed), tuple(report.reasons)
        except Exception as exc:  # fail-closed: 검증기 예외는 실패로 보고 재시도 없이 fallback
            passed, reasons = False, (f"validator_error: {type(exc).__name__}",)
            update["fail_reason"] = "validator_error"
        latency = _ms(start)

        needs_approval = False
        if passed and state["source"] == "model" and spec.approval is not None:
            try:
                needs_approval = bool(spec.approval.required(state["ctx"], out))
            except Exception:  # 판단 불가 → 사람에게 묻는다 (fail-closed)
                needs_approval = True

        trace = list(state["trace"])
        last = trace[-1]
        trace[-1] = dataclasses.replace(
            last,
            passed=passed,
            reasons=(*last.reasons, *reasons),
            latency_ms=last.latency_ms + latency,
        )
        update.update(
            {"passed": passed, "reasons": reasons, "needs_approval": needs_approval, "trace": trace}
        )
        return update

    def approve(state: HarnessState) -> dict[str, Any]:
        # 재개 시 이 노드는 처음부터 다시 실행된다 → interrupt 말고는 아무 부수효과도 두지 않는다.
        assert spec.approval is not None
        view = spec.approval.view(state["ctx"], state["output"])
        decision, timeout = approval_mod.unpack_payload(interrupt(view))
        update = approval_mod.interpret(
            decision,
            timeout=timeout,
            edits=state["edits"],
            max_edits=state["max_edits"],
            passed=state["passed"],
        )
        if isinstance(decision, Edit) and not update.get("fail_reason"):
            edited = decision.output
            record: AttemptRecord[Any] = AttemptRecord(
                attempt=state["attempts"],
                source="human_edit",
                outcome="output",
                output=_trace_output(edited),
                passed=None,
                reasons=(),
                latency_ms=0.0,
                tokens=0,
            )
            update.update(
                {
                    "output": edited,
                    "edits": state["edits"] + 1,
                    "source": "human_edit",
                    "passed": None,
                    "reasons": (),
                    "trace": [*state["trace"], record],
                }
            )
        return update

    async def finalize(state: HarnessState, runtime: Runtime[HarnessContext]) -> dict[str, Any]:
        committed = False
        if spec.commit is not None:
            key = idempotency_key(state["thread_id"], state["attempts"])
            await spec.commit(state["ctx"], state["output"], key, runtime.context.deps)
            committed = True
        return {
            "status": "ok",
            "final": state["output"],
            "fail_reason": None,
            "committed": committed,
        }

    def fallback(state: HarnessState) -> dict[str, Any]:
        out = spec.fallback(state["ctx"], list(state["trace"]))
        return {"status": "fallback", "final": out, "fail_reason": routes.fallback_reason(state)}

    g: StateGraph[HarnessState, HarnessContext, HarnessState, HarnessState] = StateGraph(
        HarnessState, context_schema=HarnessContext
    )
    g.add_node(routes.PREPARE, prepare)
    g.add_node(routes.GENERATE, generate)
    g.add_node(routes.VALIDATE, validate)
    g.add_node(routes.FINALIZE, finalize)
    g.add_node(routes.FALLBACK, fallback)
    g.add_edge(START, routes.PREPARE)
    g.add_edge(routes.PREPARE, routes.GENERATE)
    g.add_conditional_edges(
        routes.GENERATE, routes.after_generate, [routes.VALIDATE, routes.GENERATE, routes.FALLBACK]
    )
    validate_targets = [routes.FINALIZE, routes.GENERATE, routes.FALLBACK]
    if spec.approval is not None:
        g.add_node(routes.APPROVE, approve)
        validate_targets.append(routes.APPROVE)
        g.add_conditional_edges(
            routes.APPROVE,
            routes.after_approve,
            [routes.FINALIZE, routes.VALIDATE, routes.FALLBACK],
        )
    g.add_conditional_edges(routes.VALIDATE, routes.after_validate, validate_targets)
    g.add_edge(routes.FINALIZE, END)
    g.add_edge(routes.FALLBACK, END)
    return g.compile(checkpointer=checkpointer)


def worst_case_steps(max_attempts: int, max_edits: int) -> int:
    """한 스레드가 실행하는 노드 수의 최댓값 (재개 구간 포함 합계).

    prepare(1) + 모델 시도마다 generate·validate(2·A) + approve(1)
    + 사람 수정마다 validate + (다시 approve | 종료)(2·E), 마지막은 fallback/finalize.
    E=0이면 approve → (Edit 한도 초과 | Reject) → fallback 으로 approve 뒤 1스텝.
    → 2 + 2·A + max(2·E, 1). 승인 없는 경로(1 + 2·A + 1)는 항상 이보다 작다.
    """
    return 2 + 2 * max_attempts + max(2 * max_edits, 1)


# recursion_limit 여유분. 설계(§4.5)의 `2 + 2·A + 2·(E+1) + 여유분`을 그대로 쓴다.
# - LangGraph는 한 실행(invoke)의 노드 수보다 한도가 1 이상 커야 한다(같으면 GraphRecursionError).
# - 한도는 실행마다 새로 센다. 재개(resume)는 approve 재실행 + validate + 다음 노드로 3스텝 이하라,
#   실제로 가장 긴 실행은 첫 실행(1 + 2·A + 1)이다. 공식은 스레드 전체 합계 기준이라 보수적이다.
# - 공식 − worst_case_steps ≥ 4 (E=0일 때 5) 이므로 위 +1 조건을 넉넉히 만족한다.
RECURSION_MARGIN = 4


def recursion_limit(max_attempts: int, max_edits: int) -> int:
    """`2 + 2·A + 2·(E+1) + 4`."""
    return 2 + 2 * max_attempts + 2 * (max_edits + 1) + RECURSION_MARGIN
