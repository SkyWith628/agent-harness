"""첨삭 spec을 실제 하네스로 돌리는 통합 테스트.

코어(Harness·harness.testing)가 아직 구현되지 않은 동안은 건너뛴다. 통합 후에는 그대로 돈다.
Harness 내부에는 기대지 않고 공개 API(run → HarnessResult)만 본다.
"""

from __future__ import annotations

import importlib
import inspect
from typing import Any

import pytest

from examples.rewrite.domain import RewriteInput, RewriteOutput
from examples.rewrite.eval import ADAPTER
from examples.rewrite.model import SimulatedRewriteModel
from examples.rewrite.spec import SPEC, RewriteDeps
from harness import Harness, HarnessResult


def _core_ready() -> bool:
    try:
        importlib.import_module("harness.testing")
        Harness(SPEC)
    except (ImportError, NotImplementedError):
        return False
    return True


pytestmark = pytest.mark.skipif(not _core_ready(), reason="코어 통합 전")

INP = RewriteInput("12월 5일 오후 3시에 35,000원 보내 줘 ㅋㅋ", "팀장님", "formal")


def _deps(**kw: float) -> RewriteDeps:
    params: dict[str, float] = {
        "p_drop_fact": 0.0,
        "p_refusal": 0.0,
        "p_unavailable": 0.0,
        "p_tone_slip": 0.0,
    }
    params.update(kw)
    return RewriteDeps(SimulatedRewriteModel(seed=1, **params))  # type: ignore[arg-type]


async def _run(deps: RewriteDeps) -> HarnessResult[Any]:
    result = await Harness(SPEC).run(INP, deps=deps)
    assert isinstance(result, HarnessResult)
    return result


async def test_spec_contract() -> None:
    testing: Any = importlib.import_module("harness.testing")
    out = testing.assert_spec_contract(SPEC, inp=INP, deps=_deps())
    if inspect.isawaitable(out):
        await out


async def test_pass_first_try() -> None:
    r = await _run(_deps())
    assert r.status == "ok" and r.attempts == 1 and r.fail_reason is None
    assert isinstance(r.output, RewriteOutput)
    for fact in ("12월 5일", "오후 3시", "35,000원"):
        assert fact in r.output.text
    assert "ㅋㅋ" not in r.output.text


async def test_always_drops_facts_falls_back_to_draft() -> None:
    r = await _run(_deps(p_drop_fact=1.0, hint_factor=1.0))
    assert r.status == "fallback" and r.attempts == 2
    assert r.fail_reason == "validation_failed"
    assert r.output == RewriteOutput(INP.draft)


async def test_refusal_twice_falls_back() -> None:
    r = await _run(_deps(p_refusal=1.0))
    assert r.status == "fallback" and r.attempts == 2 and r.fail_reason == "refusal"


async def test_outage_no_retry() -> None:
    deps = _deps(p_unavailable=1.0)
    r = await _run(deps)
    assert r.status == "fallback" and r.attempts == 1 and r.fail_reason == "unavailable"
    assert isinstance(deps.model, SimulatedRewriteModel) and deps.model.calls == 1


async def test_oracle_on_real_run() -> None:
    case = {
        "input": {"draft": INP.draft, "recipient": INP.recipient, "formality": INP.formality},
        "must_keep": ["12월 5일", "오후 3시", "35,000원"],
        "must_not_contain": ["ㅋㅋ"],
    }
    assert ADAPTER.oracle(case, await _run(_deps())) == (True, "ok")
    fell = await _run(_deps(p_unavailable=1.0))
    assert ADAPTER.oracle(case, fell) == (True, "fallback_safe")
