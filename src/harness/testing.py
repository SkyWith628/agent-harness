"""적용 프로젝트·테스트용 도구 (docs/design.md §6).

- `scripted(outcomes)`: 정해 둔 순서대로 GenOutcome을 내는 가짜 generate
- `assert_spec_contract(spec, inp=..., deps=...)`: 다른 프로젝트가 자기 spec을 검사하는
  적합성 테스트
"""

from __future__ import annotations

import dataclasses
from collections.abc import Iterable, Sequence
from typing import Any

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer

from harness.harness import Harness, check_config
from harness.serde import make_serde
from harness.spec import (
    Approve,
    AttemptRecord,
    ConfigError,
    Decision,
    GenOutcome,
    HarnessResult,
    HarnessSpec,
    Pending,
    Persistence,
)


class Scripted[O]:
    """스크립트대로 응답하는 async generate. 항목이 예외 인스턴스면 그 예외를 던진다.

    `calls`(호출 횟수)와 `histories`(호출 때 받은 trace 길이)를 남겨 테스트에서 확인할 수 있다.
    """

    def __init__(self, outcomes: Iterable[GenOutcome[O] | BaseException]) -> None:
        self._outcomes: list[GenOutcome[O] | BaseException] = list(outcomes)
        self.calls = 0
        self.histories: list[int] = []

    async def __call__(
        self, _ctx: Any, history: list[AttemptRecord[O]], _deps: Any
    ) -> GenOutcome[O]:
        if self.calls >= len(self._outcomes):
            raise AssertionError(
                f"scripted: 준비한 응답 {len(self._outcomes)}개를 다 썼는데 generate가 또 불렸다"
            )
        item = self._outcomes[self.calls]
        self.calls += 1
        self.histories.append(len(history))
        if isinstance(item, BaseException):
            raise item
        return item


def scripted[O](outcomes: Sequence[GenOutcome[O] | BaseException]) -> Scripted[O]:
    """`scripted([GenOutcome.refusal(), GenOutcome.ok("답")])` 처럼 쓴다."""
    return Scripted(outcomes)


def _roundtrip(serde: JsonPlusSerializer, label: str, value: Any) -> None:
    try:
        restored = serde.loads_typed(serde.dumps_typed(value))
    except Exception as exc:
        raise AssertionError(
            f"{label}을(를) 체크포인터 직렬화기로 저장·복원하지 못했다 "
            f"({type(exc).__name__}: {exc}). "
            "state 값은 dataclass·dict·list·str·int·float·bool·None 조합이어야 한다"
        ) from exc
    if restored != value:
        raise AssertionError(
            f"{label}이(가) 직렬화 왕복 후 달라졌다: {value!r} → {restored!r}. "
            "dict로 돌아왔다면 그 타입을 spec.serde_types에 등록하라. "
            "체크포인터는 tuple을 list로 되돌려 주므로 필드는 list를 쓰고, 모듈 최상위에 정의한 "
            "dataclass인지, __eq__가 값 비교인지 확인하라"
        )


async def assert_spec_contract(
    spec: HarnessSpec[Any, Any, Any, Any],
    *,
    inp: Any,
    deps: Any,
    approve: Decision = Approve(),  # noqa: B008 — frozen dataclass라 공유해도 안전
) -> HarnessResult[Any]:
    """spec이 하네스 계약을 지키는지 검사한다. 어기면 AssertionError, 통과하면 실행 결과를 돌려준다.

    1. 설정 조합: Harness가 받아 주는 조합인가 (sqlite/postgres는 메모리 저장소로 대신 검사)
    2. 실행: 끝나거나 Pending → `approve` 결정으로 재개해 결과까지 간다
    3. 직렬화: inp·ctx·output이 허용 목록 직렬화기로 왕복된다 (빠진 타입은 spec.serde_types에)
    4. fallback: 빈 기록으로 불러도 예외가 없다
    """
    # 1. 설정 조합
    probe = InMemorySaver() if spec.persistence in ("sqlite", "postgres") else None
    try:
        check_config(spec, probe)
    except ConfigError as exc:
        raise AssertionError(f"spec {spec.name!r}의 설정 조합이 잘못됐다: {exc}") from exc

    # 2. 실행 — 승인이 있으면 메모리 저장소, 없으면 저장 없이 돌린다
    persistence: Persistence = "memory" if spec.approval is not None else "none"
    harness = Harness(dataclasses.replace(spec, persistence=persistence))
    try:
        outcome = await harness.run(inp, deps=deps)
        for _ in range(spec.max_edits + 2):
            if not isinstance(outcome, Pending):
                break
            outcome = await harness.resume(outcome.thread_id, approve, deps=deps)
    except AssertionError:
        raise
    except Exception as exc:
        raise AssertionError(
            f"spec {spec.name!r} 실행 중 예외: {type(exc).__name__}: {exc}"
        ) from exc
    if isinstance(outcome, Pending):
        raise AssertionError(
            f"spec {spec.name!r}: 결정 {approve!r}으로 재개해도 승인 대기가 끝나지 않는다"
        )
    if outcome.status not in ("ok", "fallback"):
        raise AssertionError(f"spec {spec.name!r}: 알 수 없는 status {outcome.status!r}")

    # 3. 직렬화 왕복
    # 엄격 모드와 같은 조건: 하네스 타입 + spec.serde_types만 복원한다
    serde = make_serde(spec)
    _roundtrip(serde, "입력(inp)", inp)
    ctx = await spec.prepare(inp, deps)
    _roundtrip(serde, "prepare 컨텍스트(ctx)", ctx)
    _roundtrip(serde, "출력(output)", outcome.output)

    # 4. fallback 무예외
    try:
        spec.fallback(ctx, [])
    except Exception as exc:
        raise AssertionError(
            f"spec {spec.name!r}: fallback이 빈 기록에서 예외를 던졌다 "
            f"({type(exc).__name__}: {exc}). fallback은 예외를 던지면 안 된다"
        ) from exc
    return outcome
