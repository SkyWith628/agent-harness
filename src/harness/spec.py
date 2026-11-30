"""공용 계약 — 하네스의 모든 공개 타입. 리드만 수정한다 (docs/design.md §3).

규칙
- state에 들어가는 값(입력 I, 컨텍스트 C, 출력 O, 기록)은 체크포인터가 직렬화할 수 있어야 한다:
  dataclass·dict·list·str·int·float·bool·None 조합. 모델 클라이언트·DB·검색기는 `deps`로만 넘긴다.
- spec의 함수는 전부 부수효과가 없어야 한다. 유일한 예외는 `commit`.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, Literal, Protocol

# 타입 매개변수 (PEP 695): I=입력, C=prepare 컨텍스트(직렬화 가능), O=출력,
# D=의존성(Runtime.context로 전달, 저장 안 됨)

Outcome = Literal["output", "refusal", "unavailable"]
Persistence = Literal["none", "memory", "sqlite", "postgres"]
Tracing = Literal["off", "on"]


class ConfigError(ValueError):
    """잘못된 spec 조합. build 시점에 던진다 (예: approval 있는데 persistence="none")."""


class ModelUnavailable(Exception):  # noqa: N818 — 도메인 용어
    """모델 장애. generate가 던지면 GenOutcome.unavailable과 같게 처리한다.

    재시도 없이 fallback으로 간다.
    """


# ── 생성 · 검증 ──────────────────────────────────────────────


@dataclass(frozen=True)
class GenOutcome[O]:
    outcome: Outcome
    output: O | None = None
    detail: str = ""  # 거절·장애 사유 (본문 아님)
    tokens: int = 0

    @staticmethod
    def ok[T](output: T, tokens: int = 0) -> GenOutcome[T]:
        return GenOutcome("output", output, "", tokens)

    @staticmethod
    def refusal(detail: str = "", tokens: int = 0) -> GenOutcome[Any]:
        return GenOutcome("refusal", None, detail, tokens)

    @staticmethod
    def unavailable(detail: str = "") -> GenOutcome[Any]:
        return GenOutcome("unavailable", None, detail, 0)


@dataclass(frozen=True)
class Report:
    passed: bool
    reasons: tuple[str, ...] = ()


@dataclass(frozen=True)
class AttemptRecord[O]:
    """시도 하나. 모델 생성과 사람 수정(Edit) 모두 남긴다."""

    attempt: int  # 모델 생성 횟수 기준 1부터. 사람 수정은 직전 attempt 번호를 쓴다
    source: Literal["model", "human_edit"]
    outcome: Outcome
    output: O | None
    passed: bool | None  # 검증 전이면 None
    reasons: tuple[str, ...]
    latency_ms: float
    tokens: int = 0


# ── 사람 승인 ────────────────────────────────────────────────


@dataclass(frozen=True)
class Approve:
    kind: Literal["approve"] = "approve"


@dataclass(frozen=True)
class Reject:
    reason: str
    kind: Literal["reject"] = "reject"


@dataclass(frozen=True)
class Edit[O]:
    output: O
    kind: Literal["edit"] = "edit"


Decision = Approve | Reject | Edit[Any]


def _always(_ctx: Any, _out: Any) -> bool:
    return True


@dataclass(frozen=True)
class ApprovalPolicy[C, O]:
    """interrupt로 사람에게 묻는다. payload는 체크포인트에 남으므로 view로 최소한만 내보낸다."""

    view: Callable[[C, O], Any]  # 승인자에게 보여 줄 직렬화 가능한 값
    required: Callable[[C, O], bool] = _always  # False면 승인 없이 finalize


# ── spec ─────────────────────────────────────────────────────


@dataclass(frozen=True)
class HarnessSpec[I, C, O, D]:
    name: str
    prepare: Callable[[I, D], Awaitable[C]]
    generate: Callable[[C, list[AttemptRecord[O]], D], Awaitable[GenOutcome[O]]]
    validate: Callable[[C, O, D], Awaitable[Report]]
    fallback: Callable[[C, list[AttemptRecord[O]]], O]  # 예외를 던지면 안 된다
    # (ctx, output, 멱등키, deps). 키로 중복 제거하는 것은 commit 구현의 의무다
    # (재개·retry_commit·동시 resume 시 같은 키로 다시 불릴 수 있다)
    commit: Callable[[C, O, str, D], Awaitable[None]] | None = None
    approval: ApprovalPolicy[C, O] | None = None
    persistence: Persistence = "none"
    tracing: Tracing = "off"
    max_attempts: int = 2  # 모델 생성 최대 횟수 (재생성 = max_attempts - 1)
    max_edits: int = 2  # 사람 수정 최대 횟수
    redact: Callable[[O], Any] | None = None  # trace에 본문 대신 남길 값 (history에도 이 값이 간다)
    # 체크포인트에 들어가는 사용자 타입(I·C·O와 그 안의 dataclass). 엄격 직렬화 허용 목록에 등록된다
    serde_types: tuple[type, ...] = ()


async def always_pass(_ctx: Any, _out: Any, _deps: Any) -> Report:
    """평가 조건 validator_off용."""
    return Report(True)


# ── 실행 결과 ────────────────────────────────────────────────

Status = Literal["ok", "fallback"]
# fail_reason 값: validation_failed | refusal | unavailable | validator_error |
#                 rejected:<사유> | timeout | edit_limit | None(성공)


@dataclass(frozen=True)
class HarnessResult[O]:
    status: Status
    output: O
    attempts: int  # 모델 생성 횟수
    edits: int
    fail_reason: str | None
    approved: bool | None  # 승인 단계를 거쳤으면 True/False, 안 거쳤으면 None
    committed: bool
    trace: tuple[AttemptRecord[Any], ...]
    latency_ms: float
    tokens: int


@dataclass(frozen=True)
class Pending:
    """승인 대기. resume/expire로 이어 간다."""

    thread_id: str
    view: Any


RunOutcome = HarnessResult[Any] | Pending


# ── 평가 어댑터 (examples/*/eval.py 가 ADAPTER 로 내보낸다) ──────────


class EvalAdapter(Protocol):
    @property
    def spec(self) -> HarnessSpec[Any, Any, Any, Any]: ...

    def make_deps(self, seed: int) -> Any:
        """케이스·반복마다 새 deps. seed로 시뮬레이션 모델을 결정적으로 만든다."""
        ...

    def parse_input(self, raw: dict[str, Any]) -> Any: ...

    def oracle(self, case: dict[str, Any], result: HarnessResult[Any]) -> tuple[bool, str]:
        """런타임 validate와 독립인 판정. (통과 여부, 사유)."""
        ...

    def auto_decide(self, view: Any) -> Decision:
        """평가 중 승인 단계를 대신하는 정책."""
        ...
