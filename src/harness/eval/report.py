"""평가 결과 기록 — CSV와 조건별 요약표.

수치는 합성 데이터 위에서 나온 값이라 조건 간 비교로만 읽는다.
"""

from __future__ import annotations

import csv
import math
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from pathlib import Path

from harness.eval.runner import ROW_FIELDS, Row


def write_csv(rows: Sequence[Row], path: Path) -> Path:
    """행을 UTF-8 CSV로 쓴다. 상위 폴더가 없으면 만든다. None은 빈 칸."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(ROW_FIELDS))
        writer.writeheader()
        for row in rows:
            writer.writerow({k: ("" if v is None else v) for k, v in asdict(row).items()})
    return path


def _percentile(values: Sequence[float], q: float) -> float:
    """nearest-rank 백분위. 빈 목록은 0."""
    if not values:
        return 0.0
    ordered = sorted(values)
    rank = max(1, math.ceil(q / 100 * len(ordered)))
    return ordered[rank - 1]


@dataclass(frozen=True)
class ConditionSummary:
    condition: str
    n: int
    errors: int
    oracle_pass_rate: float  # fallback이 안전하게 끝난 경우도 통과로 센다
    success_rate: float  # status ok 이면서 oracle 통과 — 실제로 쓸 수 있는 결과
    harmful_rate: float  # status ok 인데 oracle 실패 — 잘못된 결과가 밖으로 나감
    fallback_rate: float
    mean_attempts: float
    p50_latency_ms: float
    p95_latency_ms: float
    total_tokens: int


def summarize(rows: Sequence[Row]) -> list[ConditionSummary]:
    """조건별 요약. 조건 순서는 행에 처음 나온 순서. 비율의 분모는 error 행을 포함한 전체 n."""
    order: list[str] = []
    groups: dict[str, list[Row]] = {}
    for row in rows:
        if row.condition not in groups:
            order.append(row.condition)
            groups[row.condition] = []
        groups[row.condition].append(row)

    out: list[ConditionSummary] = []
    for cond in order:
        g = groups[cond]
        n = len(g)
        done = [r for r in g if r.status != "error"]
        latencies = [r.latency_ms for r in done]
        out.append(
            ConditionSummary(
                condition=cond,
                n=n,
                errors=n - len(done),
                oracle_pass_rate=sum(r.oracle_pass for r in g) / n,
                success_rate=sum(r.status == "ok" and r.oracle_pass for r in g) / n,
                harmful_rate=sum(r.status == "ok" and not r.oracle_pass for r in g) / n,
                fallback_rate=sum(r.fell_back for r in g) / n,
                mean_attempts=(sum(r.attempts for r in done) / len(done)) if done else 0.0,
                p50_latency_ms=_percentile(latencies, 50),
                p95_latency_ms=_percentile(latencies, 95),
                total_tokens=sum(r.tokens for r in g),
            )
        )
    return out


def format_summary(rows: Sequence[Row]) -> str:
    """고정폭 요약표 문자열."""
    header = (
        "condition",
        "n",
        "err",
        "oracle",
        "success",
        "harmful",
        "fallback",
        "attempts",
        "p50ms",
        "p95ms",
        "tokens",
    )
    lines = [header]
    for s in summarize(rows):
        lines.append(
            (
                s.condition,
                str(s.n),
                str(s.errors),
                f"{s.oracle_pass_rate:.1%}",
                f"{s.success_rate:.1%}",
                f"{s.harmful_rate:.1%}",
                f"{s.fallback_rate:.1%}",
                f"{s.mean_attempts:.2f}",
                f"{s.p50_latency_ms:.1f}",
                f"{s.p95_latency_ms:.1f}",
                str(s.total_tokens),
            )
        )
    widths = [max(len(line[i]) for line in lines) for i in range(len(header))]
    rendered = [
        "  ".join(
            cell.ljust(w) if i == 0 else cell.rjust(w)
            for i, (cell, w) in enumerate(zip(line, widths, strict=True))
        )
        for line in lines
    ]
    rendered.insert(1, "-" * len(rendered[0]))
    return "\n".join(rendered)
