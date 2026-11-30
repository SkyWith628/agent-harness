"""평가 러너 — 케이스 × 조건 × 반복을 돌려 행(Row)으로 모은다 (docs/design.md §5).

- 결과는 합성 데이터(시뮬레이션 모델) 위에서 나온 값이다.
  절대 성능이 아니라 조건 간 비교로만 읽는다.
- seed는 (케이스 id, 반복 번호)로만 정한다. 조건이 달라도 seed가 같다
  → 같은 시뮬레이션 모델 거동 위에서 조건만 바꿔 비교한다.
- 채점은 어댑터의 `oracle`만 쓴다. spec의 런타임 `validate`로 채점하면 순환 논리다.
- 승인 단계는 `adapter.auto_decide`로 대신하고, 재개를 위해 persistence를 "memory"로 강제한다.
- 행 하나가 예외로 죽어도 평가 전체는 멈추지 않는다 (status="error").
"""

from __future__ import annotations

import hashlib
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, fields, replace
from typing import Any, Literal, Protocol

from harness.eval.conditions import AnySpec, Condition
from harness.harness import Harness
from harness.spec import Decision, EvalAdapter, HarnessResult, Pending, Persistence, RunOutcome

RowStatus = Literal["ok", "fallback", "error"]


class HarnessLike(Protocol):
    """러너가 쓰는 Harness의 최소 표면. 테스트에서 가짜로 바꿔 끼운다."""

    async def run(self, inp: Any, *, deps: Any, thread_id: str | None = None) -> RunOutcome: ...

    async def resume(self, thread_id: str, decision: Decision, *, deps: Any) -> RunOutcome: ...


type HarnessFactory = Callable[[AnySpec], HarnessLike]


@dataclass(frozen=True)
class Row:
    """CSV 한 줄. 필드 순서가 곧 CSV 열 순서다."""

    case_id: str
    condition: str
    run: int
    attempts: int
    edits: int
    status: RowStatus
    oracle_pass: bool
    oracle_reason: str
    fell_back: bool
    fail_reason: str | None
    approved: bool | None
    committed: bool
    latency_ms: float
    tokens: int


ROW_FIELDS: tuple[str, ...] = tuple(f.name for f in fields(Row))


def seed_for(case_id: str, run: int) -> int:
    """(케이스 id, 반복 번호) → 안정적인 seed. 프로세스마다 바뀌는 hash()는 쓰지 않는다."""
    digest = hashlib.sha256(f"{case_id}\x00{run}".encode()).digest()
    return int.from_bytes(digest[:8], "big") & 0x7FFF_FFFF_FFFF_FFFF


def eval_spec(spec: AnySpec) -> AnySpec:
    """평가용 저장 방식. 승인이 있으면 재개용 "memory", 없으면 "none".

    sqlite/postgres는 외부 checkpointer가 필요하고, 평가가 디스크·DB에 흔적을 남길 이유도 없다.
    """
    persistence: Persistence = "memory" if spec.approval is not None else "none"
    if spec.persistence == persistence:
        return spec
    return replace(spec, persistence=persistence)


def _max_decisions(spec: AnySpec) -> int:
    # 승인 1회 + Edit마다 재승인. 넘으면 auto_decide가 끝나지 않는 정책이다.
    return spec.max_edits + 2


async def _run_one(
    harness: HarnessLike,
    spec: AnySpec,
    adapter: EvalAdapter,
    case: dict[str, Any],
    thread_id: str,
    deps: Any,
) -> HarnessResult[Any]:
    outcome = await harness.run(adapter.parse_input(case["input"]), deps=deps, thread_id=thread_id)
    decisions = 0
    while isinstance(outcome, Pending):
        decisions += 1
        if decisions > _max_decisions(spec):
            raise RuntimeError(f"승인 대기가 {decisions - 1}회를 넘었다: {thread_id}")
        outcome = await harness.resume(
            outcome.thread_id, adapter.auto_decide(outcome.view), deps=deps
        )
    return outcome


async def run_eval(
    adapter: EvalAdapter,
    cases: Sequence[dict[str, Any]],
    conditions: Sequence[tuple[str, Condition]],
    repeat: int = 1,
    *,
    harness_factory: HarnessFactory = Harness,
) -> list[Row]:
    """케이스 × 조건 × 반복을 순서대로 돌린다. 순서: 케이스 → 반복 → 조건."""
    if repeat < 1:
        raise ValueError("repeat는 1 이상이어야 한다")

    harnesses: list[tuple[str, AnySpec, HarnessLike | Exception]] = []
    for name, cond in conditions:
        spec = eval_spec(cond(adapter.spec))
        try:
            harnesses.append((name, spec, harness_factory(spec)))
        except Exception as exc:  # 잘못된 조합(ConfigError 등)도 행으로 남긴다
            harnesses.append((name, spec, exc))

    rows: list[Row] = []
    for case in cases:
        case_id = str(case["id"])
        for run in range(1, repeat + 1):
            seed = seed_for(case_id, run)
            for name, spec, harness in harnesses:
                started = time.perf_counter()
                try:
                    if isinstance(harness, Exception):
                        raise harness
                    deps = adapter.make_deps(seed)
                    thread_id = f"eval:{case_id}:{name}:{run}"
                    result = await _run_one(harness, spec, adapter, case, thread_id, deps)
                    passed, reason = adapter.oracle(case, result)
                except Exception as exc:
                    rows.append(
                        _error_row(case_id, name, run, exc, (time.perf_counter() - started) * 1000)
                    )
                    continue
                rows.append(_result_row(case_id, name, run, result, bool(passed), str(reason)))
    return rows


def _result_row(
    case_id: str,
    condition: str,
    run: int,
    result: HarnessResult[Any],
    passed: bool,
    reason: str,
) -> Row:
    return Row(
        case_id=case_id,
        condition=condition,
        run=run,
        attempts=result.attempts,
        edits=result.edits,
        status=result.status,
        oracle_pass=passed,
        oracle_reason=reason,
        fell_back=result.status == "fallback",
        fail_reason=result.fail_reason,
        approved=result.approved,
        committed=result.committed,
        latency_ms=round(result.latency_ms, 3),
        tokens=result.tokens,
    )


def _error_row(case_id: str, condition: str, run: int, exc: Exception, latency_ms: float) -> Row:
    return Row(
        case_id=case_id,
        condition=condition,
        run=run,
        attempts=0,
        edits=0,
        status="error",
        oracle_pass=False,
        oracle_reason="",
        fell_back=False,
        fail_reason=f"exception:{type(exc).__name__}",
        approved=None,
        committed=False,
        latency_ms=round(latency_ms, 3),
        tokens=0,
    )
