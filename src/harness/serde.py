"""체크포인트 직렬화 허용 목록.

LangGraph 기본 직렬화기는 등록되지 않은 타입도 경고와 함께 복원하고,
`LANGGRAPH_STRICT_MSGPACK=true`면 차단한다. 하네스는 자기 타입과 spec.serde_types를
명시적으로 등록해 두 모드에서 똑같이 동작하게 한다.
"""

from __future__ import annotations

from typing import Any

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer

from harness.spec import AttemptRecord, HarnessSpec

# state에 들어가는 하네스 타입
_HARNESS_TYPES: tuple[type, ...] = (AttemptRecord,)


def allowlist(spec: HarnessSpec[Any, Any, Any, Any]) -> list[tuple[str, str]]:
    seen: dict[tuple[str, str], None] = {}
    for t in (*_HARNESS_TYPES, *spec.serde_types):
        seen[(t.__module__, t.__qualname__)] = None
    return list(seen)


def make_serde(spec: HarnessSpec[Any, Any, Any, Any]) -> JsonPlusSerializer:
    """허용 목록만 복원하는 직렬화기 (내부 InMemorySaver와 적합성 검사가 쓴다)."""
    return JsonPlusSerializer(allowed_msgpack_modules=allowlist(spec))


def apply(
    saver: BaseCheckpointSaver[Any], spec: HarnessSpec[Any, Any, Any, Any]
) -> BaseCheckpointSaver[Any]:
    """넘겨받은 checkpointer에 허용 목록을 더한다. 직렬화기가 허용 목록을 모르면 그대로 둔다."""
    return saver.with_allowlist(allowlist(spec))
