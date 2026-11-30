"""CS 응대 데모 — 실제 sqlite 체크포인터로 승인 대기 → 프로세스 재시작 → 재개.

    uv run python -m examples.cs_reply.demo

모델은 시뮬레이션(키 없음, 결정적)이고 주문·송장은 가상 데이터다. 추적은 이 데모에서 끈다.
"""

from __future__ import annotations

import asyncio
import dataclasses
import tempfile
from pathlib import Path

import aiosqlite
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

from examples.cs_reply.domain import CsInput, InMemoryOutbox
from examples.cs_reply.fixtures import order_store
from examples.cs_reply.model import SimulatedCsModel
from examples.cs_reply.spec import SPEC, CsDeps
from harness import Approve, Decision, Harness, HarnessResult, Pending, Reject, RunOutcome
from harness.serde import make_serde

DEMO_SPEC = dataclasses.replace(SPEC, tracing="off")

CASES = [
    ("ship", CsInput("주문한 거 언제 도착하나요? 주문번호 JG-240101입니다.", "JG-240101")),
    ("refund", CsInput("환불해 주세요. 마음이 바뀌었어요.", "JG-240104")),
    ("claim", CsInput("상품이 파손되어 도착했어요.", "JG-240102")),
]
DECISIONS: dict[str, Decision] = {"refund": Reject("refund_policy"), "claim": Approve()}


def show(tag: str, out: RunOutcome) -> None:
    if isinstance(out, Pending):
        print(f"  [{tag:6}] ⏸  승인 대기  view={out.view}")
        return
    assert isinstance(out, HarnessResult)
    mark = "✅" if out.status == "ok" else "↩️"
    tries = " → ".join(
        f"{r.attempt}:{'통과' if r.passed else ','.join(r.reasons) or r.outcome}" for r in out.trace
    )
    print(
        f"  [{tag:6}] {mark} {out.status:8} 시도 {out.attempts}회 ({tries})"
        f"  fail={out.fail_reason}  발송={out.committed}"
    )
    print(f"           └ {out.output.text}")


def saver(conn: aiosqlite.Connection) -> AsyncSqliteSaver:
    # 허용 목록 직렬화기를 직접 넘긴다 — 기본 직렬화기는 등록 안 된 타입을 경고와 함께 복원한다
    return AsyncSqliteSaver(conn, serde=make_serde(DEMO_SPEC))


async def main() -> None:
    db = Path(tempfile.mkdtemp()) / "cs_demo.sqlite"
    outbox = InMemoryOutbox()

    def deps(seed: int) -> CsDeps:
        return CsDeps(model=SimulatedCsModel(seed=seed), orders=order_store(), outbox=outbox)

    print("1) 문의 3건 실행 (sqlite 체크포인터)")
    async with aiosqlite.connect(db) as conn:
        h = Harness(DEMO_SPEC, checkpointer=saver(conn))
        for i, (tag, inp) in enumerate(CASES):
            show(tag, await h.run(inp, deps=deps(i), thread_id=f"demo-{tag}"))

    print("\n2) 프로세스 재시작 — 새 Harness가 같은 sqlite 파일에서 승인 대기를 이어 간다")
    async with aiosqlite.connect(db) as conn:
        h = Harness(DEMO_SPEC, checkpointer=saver(conn))
        for i, (tag, _) in enumerate(CASES):
            if tag in DECISIONS:
                decision = DECISIONS[tag]
                print(f"  [{tag:6}] 담당자 결정: {type(decision).__name__}")
                show(tag, await h.resume(f"demo-{tag}", decision, deps=deps(i)))

    print(f"\n3) 발송함: {len(outbox.sent)}건, 중복 차단 {outbox.duplicates}건")
    for key, msg in outbox.sent.items():
        print(f"  {key}  {msg.order_id}")


if __name__ == "__main__":
    asyncio.run(main())
