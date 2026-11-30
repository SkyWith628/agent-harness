"""CS 응대 도메인 — 입력·컨텍스트·출력 타입, 결정론 분류기, 주문 저장소, 발송함.

직구곰(원본)의 원칙을 단순화해 옮긴다: 돈과 사실은 결정론 코드가 다루고, LLM은 문구만 쓴다.
- 문의 분류는 키워드 규칙(LLM 아님). 민감 여부(환불·클레임)도 이 결과로만 정한다.
- 주문 사실(상태·송장·도착 예정일)은 저장소 조회 결과만 믿는다.
데이터는 전부 가상이다. 원본 레포를 import하지 않는다.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal, Protocol

Category = Literal["shipping", "stock", "refund", "claim", "other"]
OrderStatus = Literal["paid", "preparing", "shipped", "delivered", "cancelled"]

# 고객에게 보이는 상태 문구. 검증기·모델 템플릿·골든셋이 같은 도메인 용어를 쓴다.
STATUS_LABELS: dict[OrderStatus, str] = {
    "paid": "결제 완료",
    "preparing": "상품 준비중",
    "shipped": "배송중",
    "delivered": "배송 완료",
    "cancelled": "주문 취소",
}

SENSITIVE: frozenset[Category] = frozenset({"refund", "claim"})

# 사람 인계 문구. 아무것도 약속하지 않는다 (환불·보상·기한 없음).
HANDOFF_TEXT = "문의 주셔서 감사합니다. 담당자가 확인 후 연락드리겠습니다."


# ── state에 들어가는 값 (직렬화 가능) ─────────────────────────


@dataclass(frozen=True)
class CsInput:
    inquiry: str  # 고객 문의 본문
    order_id: str


@dataclass(frozen=True)
class CsCtx:
    """prepare 결과. 주문 사실은 저장소에서 복사한 값만 담는다 (고객 이름 등 PII는 넣지 않는다)."""

    inquiry: str  # 실모델 프롬프트용. 승인 view에는 내보내지 않는다
    order_id: str
    category: Category
    order_found: bool
    status: OrderStatus | None = None
    tracking: str | None = None
    eta: str | None = None  # 예: "12월 3일"
    item: str | None = None
    in_stock: bool | None = None

    @property
    def status_label(self) -> str | None:
        return STATUS_LABELS[self.status] if self.status else None


@dataclass(frozen=True)
class Reply:
    text: str


# ── 결정론 분류기 ────────────────────────────────────────────

# 우선순위 순서. 민감한 범주가 먼저 이긴다 ("파손돼서 환불" → refund).
_KEYWORDS: tuple[tuple[Category, tuple[str, ...]], ...] = (
    ("refund", ("환불", "반품", "취소", "돌려받", "돈 돌려")),
    ("claim", ("파손", "불량", "잘못 왔", "오배송", "누락", "고장", "깨져", "찢어", "불쾌")),
    ("shipping", ("배송", "송장", "운송장", "택배", "도착", "언제 와", "출고")),
    ("stock", ("재고", "품절", "입고")),
)


def classify(inquiry: str) -> Category:
    """키워드 규칙으로 범주를 정한다. 어느 것에도 안 걸리면 other."""
    text = inquiry.strip()
    for category, words in _KEYWORDS:
        if any(w in text for w in words):
            return category
    return "other"


# ── 의존성 (state 밖, deps로만 전달) ──────────────────────────


@dataclass(frozen=True)
class Order:
    order_id: str
    status: OrderStatus
    item: str
    in_stock: bool
    customer: str  # 가상 고객명. prepare가 ctx로 복사하지 않는다 (PII 최소화 시연)
    tracking: str | None = None
    eta: str | None = None


class OrderStore(Protocol):
    def get(self, order_id: str) -> Order | None: ...


class InMemoryOrderStore:
    def __init__(self, orders: dict[str, Order]) -> None:
        self._orders = dict(orders)

    def get(self, order_id: str) -> Order | None:
        return self._orders.get(order_id)


@dataclass(frozen=True)
class SentMessage:
    key: str
    order_id: str
    text: str


class Outbox(Protocol):
    def send(self, key: str, order_id: str, text: str) -> bool:
        """보냈으면 True, 같은 키로 이미 보냈으면 False(no-op)."""
        ...


@dataclass
class InMemoryOutbox:
    """멱등 발송함. 같은 키의 두 번째 발송은 아무것도 하지 않고 duplicates만 센다.

    실서비스라면 메시지 API의 idempotency key나 (key UNIQUE) 테이블이 이 역할을 한다.
    """

    sent: dict[str, SentMessage] = field(default_factory=dict)
    duplicates: int = 0

    def send(self, key: str, order_id: str, text: str) -> bool:
        if key in self.sent:
            self.duplicates += 1
            return False
        self.sent[key] = SentMessage(key, order_id, text)
        return True
