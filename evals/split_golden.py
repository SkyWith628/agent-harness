"""첨삭 골든셋을 dev / holdout으로 나눈다. 근거: docs/decisions.md 2026-12-03.

- 기본 세트 60건(rewrite + rewrite_extra) → 격식(casual·polite·formal)별로 층화
- 어려운 세트 40건(rewrite_hard) → 유형(type)별로 층화

묶음마다 id 순 정렬 뒤 번갈아 배정한다 → 두 쪽의 묶음 비율이 거의 같다.
결정론이라 다시 돌려도 같은 파일이 나온다. holdout은 하네스 편집기에 보여 주지 않는다.

    python evals/split_golden.py
"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

GOLDEN = Path(__file__).resolve().parent / "golden"

type Case = dict[str, Any]


def by_formality(case: Case) -> str:
    return str(case["input"]["formality"])


def by_type(case: Case) -> str:
    return str(case["type"])


def split(
    cases: list[Case], stratum: Callable[[Case], str], order: tuple[str, ...]
) -> tuple[list[Case], list[Case]]:
    """`order`는 묶음 순서. 바꾸면 배정이 바뀐다 (이미 측정에 쓴 분할은 순서를 고정한다)."""
    unknown = {stratum(c) for c in cases} - set(order)
    if unknown:
        raise ValueError(f"order에 없는 묶음: {sorted(unknown)}")
    dev: list[Case] = []
    holdout: list[Case] = []
    n = 0  # 묶음을 넘어 이어 센다 → 홀수 크기 묶음이 있어도 양쪽 건수가 맞는다
    for key in order:
        for case in sorted((c for c in cases if stratum(c) == key), key=lambda c: c["id"]):
            (dev if n % 2 == 0 else holdout).append(case)
            n += 1
    by_id = lambda c: c["id"]  # noqa: E731
    return sorted(dev, key=by_id), sorted(holdout, key=by_id)


def _read(name: str) -> list[Case]:
    lines = (GOLDEN / name).read_text(encoding="utf-8").splitlines()
    return [json.loads(line) for line in lines if line.strip()]


def _write(name: str, cases: list[Case]) -> None:
    text = "".join(json.dumps(c, ensure_ascii=False) + "\n" for c in cases)
    (GOLDEN / name).write_text(text, encoding="utf-8")


HARD_TYPES = ("long", "similar", "down", "slang", "condition")

# (원본 파일들, 층화 기준, 묶음 순서, dev 파일, holdout 파일)
SPLITS: tuple[tuple[tuple[str, ...], Callable[[Case], str], tuple[str, ...], str, str], ...] = (
    (
        ("rewrite.jsonl", "rewrite_extra.jsonl"),
        by_formality,
        ("casual", "polite", "formal"),
        "rewrite_dev.jsonl",
        "rewrite_holdout.jsonl",
    ),
    (
        ("rewrite_hard.jsonl",),
        by_type,
        HARD_TYPES,
        "rewrite_hard_dev.jsonl",
        "rewrite_hard_holdout.jsonl",
    ),
)


def main() -> None:
    for sources, stratum, order, dev_name, holdout_name in SPLITS:
        dev, holdout = split([c for name in sources for c in _read(name)], stratum, order)
        _write(dev_name, dev)
        _write(holdout_name, holdout)
        print(f"{dev_name} {len(dev)} / {holdout_name} {len(holdout)}")


if __name__ == "__main__":
    main()
