"""`harness eval` 명령 (docs/design.md §5).

    harness eval --spec examples.rewrite.eval:ADAPTER --golden evals/golden/rewrite.jsonl \\
        --conditions loop_off,loop_on --repeat 3

골든 파일은 JSONL: 한 줄에 객체 하나, 최소 "id"와 "input". 케이스 객체 전체가 oracle로 넘어간다.
결과는 합성 데이터 위의 값이라 조건 간 비교로만 의미가 있다.
"""

from __future__ import annotations

import argparse
import asyncio
import importlib
import json
import os
import sys
from collections.abc import Sequence
from datetime import datetime
from pathlib import Path
from typing import Any

from harness.eval.conditions import CONDITIONS, resolve_conditions
from harness.eval.report import format_summary, write_csv
from harness.eval.runner import HarnessFactory, run_eval
from harness.harness import Harness
from harness.spec import EvalAdapter

_ADAPTER_ATTRS = ("spec", "make_deps", "parse_input", "oracle", "auto_decide")


def load_adapter(ref: str) -> EvalAdapter:
    """ "module:ATTR" → EvalAdapter 객체. 현재 폴더를 import 경로에 넣는다 (examples.* 용)."""
    module_name, sep, attr = ref.partition(":")
    if not sep or not module_name or not attr:
        raise ValueError(f'--spec은 "module:ATTR" 형식이어야 한다: {ref!r}')
    cwd = os.getcwd()
    if cwd not in sys.path:
        sys.path.insert(0, cwd)
    module = importlib.import_module(module_name)
    try:
        obj = getattr(module, attr)
    except AttributeError as exc:
        raise ValueError(f"{module_name}에 {attr}가 없다") from exc
    missing = [a for a in _ADAPTER_ATTRS if not hasattr(obj, a)]
    if missing:
        raise ValueError(f"{ref}는 EvalAdapter가 아니다 (없는 속성: {', '.join(missing)})")
    adapter: EvalAdapter = obj
    return adapter


def load_golden(path: Path, limit: int | None = None) -> list[dict[str, Any]]:
    """JSONL 골든셋을 읽는다. 빈 줄은 건너뛴다. id 중복·필수 키 누락은 ValueError."""
    cases: list[dict[str, Any]] = []
    seen: set[str] = set()
    with path.open(encoding="utf-8") as f:
        for lineno, line in enumerate(f, 1):
            if not line.strip():
                continue
            try:
                case = json.loads(line)
            except json.JSONDecodeError as exc:
                raise ValueError(f"{path}:{lineno}: JSON이 아니다 ({exc.msg})") from exc
            if not isinstance(case, dict) or "id" not in case or "input" not in case:
                raise ValueError(f'{path}:{lineno}: "id"와 "input"이 있는 객체여야 한다')
            case_id = str(case["id"])
            if case_id in seen:
                raise ValueError(f"{path}:{lineno}: 중복 id {case_id!r}")
            seen.add(case_id)
            cases.append(case)
            if limit is not None and len(cases) >= limit:
                break
    return cases


def _positive_int(value: str) -> int:
    n = int(value)
    if n < 1:
        raise argparse.ArgumentTypeError("1 이상이어야 한다")
    return n


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="harness eval",
        description="조건별 평가. 결과는 합성 데이터 기준이며 조건 간 비교로만 읽는다.",
    )
    p.add_argument("--spec", required=True, help='EvalAdapter 위치 "module:ATTR"')
    p.add_argument("--golden", required=True, type=Path, help="골든셋 JSONL")
    p.add_argument(
        "--conditions",
        default="loop_off,loop_on",
        help=f"쉼표로 구분 (가능: {', '.join(CONDITIONS)})",
    )
    p.add_argument("--repeat", type=_positive_int, default=1, help="케이스·조건당 반복 횟수")
    p.add_argument("--out", type=Path, default=None, help="CSV 경로 (기본 evals/results/...)")
    p.add_argument("--limit", type=_positive_int, default=None, help="앞에서 N개 케이스만")
    return p


def main(
    argv: Sequence[str] | None = None, *, harness_factory: HarnessFactory | None = None
) -> int:
    """진입점. 0=완료, 1=error 행 있음, 2=설정 오류. 앞의 "eval" 하위 명령은 생략해도 된다."""
    args_list = list(sys.argv[1:] if argv is None else argv)
    if args_list[:1] == ["eval"]:
        args_list = args_list[1:]
    args = _parser().parse_args(args_list)

    try:
        adapter = load_adapter(args.spec)
        conditions = resolve_conditions(args.conditions.split(","))
        cases = load_golden(args.golden, args.limit)
    except (ValueError, ImportError, OSError) as exc:
        print(f"harness eval: {exc}", file=sys.stderr)
        return 2
    if not cases:
        print(f"harness eval: 케이스가 없다: {args.golden}", file=sys.stderr)
        return 2

    rows = asyncio.run(
        run_eval(
            adapter,
            cases,
            conditions,
            args.repeat,
            harness_factory=harness_factory or Harness,
        )
    )

    out: Path = args.out or Path("evals/results") / (
        f"{adapter.spec.name}-{datetime.now():%Y%m%d-%H%M%S}.csv"
    )
    write_csv(rows, out)
    print(format_summary(rows))
    print(f"\n{len(rows)}행 → {out}  (합성 데이터 · 조건 간 비교용)")
    return 1 if any(r.status == "error" for r in rows) else 0
