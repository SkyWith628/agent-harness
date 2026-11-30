"""가상 주문 데이터. 주문번호(JG-24xxxx)·송장(ZG + 10자리)·고객명 모두 지어낸 값이다."""

from __future__ import annotations

from examples.cs_reply.domain import InMemoryOrderStore, Order

ORDERS: dict[str, Order] = {
    o.order_id: o
    for o in (
        Order(
            "JG-240101",
            "shipped",
            "무선 이어폰 케이스",
            True,
            "가상고객01",
            "ZG4810000011",
            "12월 2일",
        ),
        Order("JG-240102", "delivered", "스테인리스 텀블러", True, "가상고객02", "ZG4810000022"),
        Order("JG-240103", "preparing", "캠핑 랜턴", False, "가상고객03"),
        Order("JG-240104", "paid", "요가 매트", True, "가상고객04"),
        Order(
            "JG-240105",
            "shipped",
            "블루투스 키보드",
            True,
            "가상고객05",
            "ZG4810000035",
            "12월 4일",
        ),
        Order("JG-240106", "cancelled", "LED 무드등", False, "가상고객06"),
        Order(
            "JG-240107", "shipped", "휴대용 선풍기", False, "가상고객07", "ZG4810000047", "12월 3일"
        ),
        Order("JG-240108", "delivered", "실리콘 주방 집게", True, "가상고객08", "ZG4810000058"),
        Order("JG-240109", "preparing", "접이식 의자", True, "가상고객09"),
        Order("JG-240110", "shipped", "무릎 담요", True, "가상고객10", "ZG4810000069", "12월 5일"),
        Order("JG-240111", "delivered", "아로마 디퓨저", False, "가상고객11", "ZG4810000070"),
        Order("JG-240112", "paid", "미니 가습기", False, "가상고객12"),
    )
}


def order_store() -> InMemoryOrderStore:
    """케이스마다 새 저장소 (복사본)."""
    return InMemoryOrderStore(ORDERS)
