"""평가 조건 — spec 덮어쓰기 (docs/design.md §5).

조건은 spec을 받아 새 spec을 돌려주는 순수 함수다. 원본 spec은 frozen이라 `dataclasses.replace`로만
바꾼다. 결과는 합성 데이터 위에서 조건끼리 비교할 때만 의미가 있다.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import replace
from typing import Any

from harness.spec import HarnessSpec, always_pass

type AnySpec = HarnessSpec[Any, Any, Any, Any]
type Condition = Callable[[AnySpec], AnySpec]


def loop_on(spec: AnySpec) -> AnySpec:
    """기준선: spec 그대로 (재생성·검증 루프 켬)."""
    return spec


def loop_off(spec: AnySpec) -> AnySpec:
    """재생성 없음: 모델 생성 1회로 끝낸다."""
    return replace(spec, max_attempts=1)


def validator_off(spec: AnySpec) -> AnySpec:
    """런타임 검증기를 끈다: 첫 출력이 그대로 통과한다."""
    return replace(spec, validate=always_pass)


CONDITIONS: dict[str, Condition] = {
    "loop_on": loop_on,
    "loop_off": loop_off,
    "validator_off": validator_off,
}


def resolve_conditions(names: Sequence[str]) -> list[tuple[str, Condition]]:
    """이름 목록 → (이름, 조건) 목록. 모르는 이름·중복·빈 목록은 ValueError."""
    cleaned = [n.strip() for n in names if n.strip()]
    if not cleaned:
        raise ValueError("조건이 비어 있다")
    unknown = [n for n in cleaned if n not in CONDITIONS]
    if unknown:
        known = ", ".join(sorted(CONDITIONS))
        raise ValueError(f"모르는 조건: {', '.join(unknown)} (가능: {known})")
    dupes = sorted({n for n in cleaned if cleaned.count(n) > 1})
    if dupes:
        raise ValueError(f"중복된 조건: {', '.join(dupes)}")
    return [(n, CONDITIONS[n]) for n in cleaned]
