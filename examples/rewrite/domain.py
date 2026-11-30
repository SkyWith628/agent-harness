"""첨삭 사례의 데이터 타입. state에 들어가는 값은 전부 직렬화 가능한 dataclass다."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

# 목표 격식. casual=반말, polite=해요체, formal=합쇼체
Formality = Literal["casual", "polite", "formal"]
FORMALITIES: tuple[Formality, ...] = ("casual", "polite", "formal")


@dataclass(frozen=True)
class RewriteInput:
    """사용자 요청 하나: 초안 + 받는 사람 + 원하는 격식."""

    draft: str
    recipient: str  # 받는 사람과의 관계 (예: "팀장님", "친구", "엄마", "고객사 담당자")
    formality: Formality


@dataclass(frozen=True)
class RewriteCtx:
    """prepare 결과. 체크포인터가 직렬화할 수 있는 값만 둔다."""

    draft: str
    recipient: str
    formality: Formality
    facts: list[str] = field(default_factory=list)  # 보존해야 할 사실 (런타임 검증의 기준)
    prompt: str = ""  # 모델에 보낼 기본 지시문 (재시도 힌트는 generate가 덧붙인다)


@dataclass(frozen=True)
class RewriteOutput:
    text: str
