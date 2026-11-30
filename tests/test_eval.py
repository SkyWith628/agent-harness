"""평가 러너 테스트 — 가짜 어댑터·가짜 Harness, 네트워크 없음."""

from __future__ import annotations

import csv
import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from harness.eval import cli
from harness.eval.conditions import CONDITIONS, loop_off, resolve_conditions, validator_off
from harness.eval.report import format_summary, summarize, write_csv
from harness.eval.runner import ROW_FIELDS, Row, eval_spec, run_eval, seed_for
from harness.spec import always_pass
from tests.fake_eval_adapter import APPROVAL_SPEC, SPEC, FakeAdapter, FakeHarness

EXPECTED_COLUMNS = [
    "case_id",
    "condition",
    "run",
    "attempts",
    "edits",
    "status",
    "oracle_pass",
    "oracle_reason",
    "fell_back",
    "fail_reason",
    "approved",
    "committed",
    "latency_ms",
    "tokens",
]


@pytest.fixture(autouse=True)
def _reset_fake() -> Iterator[None]:
    FakeHarness.instances.clear()
    yield
    FakeHarness.instances.clear()


def _cases() -> list[dict[str, Any]]:
    return [
        {"id": "a", "input": {"bad_first": 0}},
        {"id": "b", "input": {"bad_first": 1}},
        {"id": "c", "input": {"bad_first": 2}},
    ]


async def _run(
    adapter: FakeAdapter, cases: list[dict[str, Any]], names: str, repeat: int = 1
) -> list[Row]:
    return await run_eval(
        adapter, cases, resolve_conditions(names.split(",")), repeat, harness_factory=FakeHarness
    )


# ── 조건 ───────────────────────────────────────────────────


def test_loop_off_sets_max_attempts_1() -> None:
    assert SPEC.max_attempts == 2
    assert loop_off(SPEC).max_attempts == 1
    assert SPEC.max_attempts == 2  # 원본은 그대로


def test_validator_off_swaps_validate() -> None:
    spec = validator_off(SPEC)
    assert spec.validate is always_pass
    assert SPEC.validate is not always_pass


def test_resolve_conditions_errors() -> None:
    assert [n for n, _ in resolve_conditions(["loop_off", " loop_on "])] == ["loop_off", "loop_on"]
    with pytest.raises(ValueError, match="모르는 조건: nope"):
        resolve_conditions(["loop_on", "nope"])
    with pytest.raises(ValueError, match="중복"):
        resolve_conditions(["loop_on", "loop_on"])
    with pytest.raises(ValueError, match="비어"):
        resolve_conditions([""])
    assert set(CONDITIONS) == {"loop_on", "loop_off", "validator_off"}


# ── 러너 ───────────────────────────────────────────────────


def test_seed_stable_and_distinct() -> None:
    assert seed_for("a", 1) == seed_for("a", 1)
    assert len({seed_for("a", 1), seed_for("a", 2), seed_for("b", 1)}) == 3


async def test_seeds_identical_across_conditions() -> None:
    adapter = FakeAdapter()
    rows = await _run(adapter, _cases(), "loop_off,loop_on,validator_off", repeat=2)
    assert len(rows) == 3 * 3 * 2
    # make_deps 순서: 케이스 → 반복 → 조건. 같은 (케이스, 반복)에서 조건 3개가 같은 seed.
    groups = [adapter.seeds[i : i + 3] for i in range(0, len(adapter.seeds), 3)]
    assert all(len(set(g)) == 1 for g in groups)
    assert [g[0] for g in groups] == [seed_for(c, r) for c in "abc" for r in (1, 2)]
    # seed가 같으면 tokens(시뮬레이션 거동)도 같다: 첫 시도가 통과하는 케이스 a
    a1 = [r for r in rows if r.case_id == "a" and r.run == 1]
    assert len({r.tokens for r in a1}) == 1


async def test_conditions_change_behaviour() -> None:
    rows = await _run(FakeAdapter(), _cases(), "loop_off,loop_on,validator_off")
    by = {(r.case_id, r.condition): r for r in rows}
    # b: 첫 시도 실패 → loop_on은 재시도로 통과, loop_off는 fallback
    assert by["b", "loop_on"].status == "ok" and by["b", "loop_on"].attempts == 2
    assert by["b", "loop_off"].fell_back and by["b", "loop_off"].attempts == 1
    assert by["b", "loop_off"].fail_reason == "validation_failed"
    # c: 두 번 다 실패 → loop_on도 fallback
    assert by["c", "loop_on"].fell_back
    # validator_off: 나쁜 초안이 그대로 ok, 하지만 oracle은 떨어뜨린다
    assert by["b", "validator_off"].status == "ok"
    assert not by["b", "validator_off"].oracle_pass
    specs = {h.spec.max_attempts for h in FakeHarness.instances}
    assert specs == {1, 2}


async def test_oracle_scores_not_validate() -> None:
    # 런타임 검증기는 lenient로 무엇이든 통과시키지만, oracle은 expected와 비교한다.
    adapter = FakeAdapter()
    cases = [{"id": "x", "input": {"bad_first": 1, "lenient": True}, "expected": "good"}]
    [row] = await _run(adapter, cases, "loop_on")
    assert row.status == "ok"  # validate 기준으로는 성공
    assert row.oracle_pass is False  # oracle 기준으로는 실패
    assert "draft" in row.oracle_reason
    assert adapter.oracle_calls == 1


async def test_pending_auto_resolved_and_memory_forced() -> None:
    adapter = FakeAdapter(APPROVAL_SPEC)
    rows = await _run(adapter, _cases()[:2], "loop_on")
    assert [r.status for r in rows] == ["ok", "ok"]
    assert all(r.approved is True and r.committed for r in rows)
    assert adapter.views == [{"preview": "good"}, {"preview": "good"}]
    assert FakeHarness.instances[0].spec.persistence == "memory"


def test_eval_spec_persistence() -> None:
    assert eval_spec(APPROVAL_SPEC).persistence == "memory"
    from dataclasses import replace

    assert eval_spec(replace(SPEC, persistence="sqlite")).persistence == "none"
    assert eval_spec(SPEC) is SPEC


async def test_exception_row_does_not_abort() -> None:
    cases = [_cases()[0], {"id": "boom", "input": {"boom": True}}, _cases()[1]]
    rows = await _run(FakeAdapter(), cases, "loop_on")
    assert [r.case_id for r in rows] == ["a", "boom", "b"]
    err = rows[1]
    assert err.status == "error"
    assert err.fail_reason == "exception:RuntimeError"
    assert err.oracle_pass is False
    assert rows[2].status == "ok"


async def test_factory_error_becomes_rows() -> None:
    def broken(_spec: Any) -> FakeHarness:
        raise NotImplementedError

    rows = await run_eval(
        FakeAdapter(), _cases(), resolve_conditions(["loop_on"]), harness_factory=broken
    )
    assert {r.fail_reason for r in rows} == {"exception:NotImplementedError"}


async def test_repeat_must_be_positive() -> None:
    with pytest.raises(ValueError):
        await _run(FakeAdapter(), _cases(), "loop_on", repeat=0)


# ── 리포트 ─────────────────────────────────────────────────


async def test_csv_columns(tmp_path: Path) -> None:
    assert list(ROW_FIELDS) == EXPECTED_COLUMNS
    rows = await _run(FakeAdapter(), _cases(), "loop_off,loop_on")
    path = write_csv(rows, tmp_path / "nested" / "out.csv")
    with path.open(encoding="utf-8") as f:
        reader = csv.DictReader(f)
        assert reader.fieldnames == EXPECTED_COLUMNS
        data = list(reader)
    assert len(data) == 6
    assert data[0]["approved"] == ""  # None은 빈 칸
    assert data[0]["oracle_pass"] in {"True", "False"}


async def test_summary() -> None:
    rows = await _run(FakeAdapter(), _cases(), "loop_off,loop_on")
    s = {x.condition: x for x in summarize(rows)}
    assert s["loop_off"].n == 3 and s["loop_on"].n == 3
    assert s["loop_off"].oracle_pass_rate == pytest.approx(1 / 3)
    assert s["loop_on"].oracle_pass_rate == pytest.approx(2 / 3)
    assert s["loop_off"].fallback_rate == pytest.approx(2 / 3)
    assert s["loop_on"].mean_attempts == pytest.approx(5 / 3)
    for x in s.values():  # success + harmful = status ok 비율
        ok = sum(r.status == "ok" for r in rows if r.condition == x.condition) / x.n
        assert x.success_rate + x.harmful_rate == pytest.approx(ok)
    table = format_summary(rows)
    assert table.splitlines()[0].split() == [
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
    ]
    assert "loop_off" in table and "33.3%" in table


# ── CLI ───────────────────────────────────────────────────


def _golden(tmp_path: Path) -> Path:
    path = tmp_path / "golden.jsonl"
    lines = [json.dumps(c, ensure_ascii=False) for c in _cases()]
    path.write_text("\n".join(lines) + "\n\n", encoding="utf-8")
    return path


def test_cli_end_to_end(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    out = tmp_path / "res.csv"
    code = cli.main(
        [
            "eval",
            "--spec",
            "tests.fake_eval_adapter:ADAPTER",
            "--golden",
            str(_golden(tmp_path)),
            "--conditions",
            "loop_off,loop_on",
            "--repeat",
            "2",
            "--limit",
            "2",
            "--out",
            str(out),
        ],
        harness_factory=FakeHarness,
    )
    assert code == 0
    with out.open(encoding="utf-8") as f:
        data = list(csv.DictReader(f))
    assert len(data) == 2 * 2 * 2  # limit 2 케이스 × 조건 2 × 반복 2
    assert {d["case_id"] for d in data} == {"a", "b"}
    printed = capsys.readouterr().out
    assert "loop_off" in printed and "합성 데이터" in printed


def test_cli_default_out(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    golden = _golden(tmp_path)
    monkeypatch.chdir(tmp_path)
    code = cli.main(
        ["--spec", "tests.fake_eval_adapter:ADAPTER", "--golden", str(golden)],
        harness_factory=FakeHarness,
    )
    assert code == 0
    [csv_path] = (tmp_path / "evals" / "results").glob("fake-*.csv")
    assert csv_path.name.startswith("fake-")


def test_cli_errors_return_2(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    golden = _golden(tmp_path)
    base = ["--golden", str(golden)]
    assert cli.main(["--spec", "no_colon", *base]) == 2
    assert cli.main(["--spec", "tests.fake_eval_adapter:NOPE", *base]) == 2
    assert cli.main(["--spec", "tests.fake_eval_adapter:SPEC", *base]) == 2
    assert (
        cli.main(["--spec", "tests.fake_eval_adapter:ADAPTER", *base, "--conditions", "loop_on,x"])
        == 2
    )
    bad = tmp_path / "bad.jsonl"
    bad.write_text('{"id": "a"}\n', encoding="utf-8")
    assert cli.main(["--spec", "tests.fake_eval_adapter:ADAPTER", "--golden", str(bad)]) == 2
    assert "input" in capsys.readouterr().err


def test_cli_error_rows_return_1(tmp_path: Path) -> None:
    golden = tmp_path / "g.jsonl"
    golden.write_text('{"id": "boom", "input": {"boom": true}}\n', encoding="utf-8")
    code = cli.main(
        [
            "--spec",
            "tests.fake_eval_adapter:ADAPTER",
            "--golden",
            str(golden),
            "--out",
            str(tmp_path / "o.csv"),
        ],
        harness_factory=FakeHarness,
    )
    assert code == 1


def test_load_golden_duplicate_id(tmp_path: Path) -> None:
    p = tmp_path / "d.jsonl"
    p.write_text('{"id": 1, "input": {}}\n{"id": "1", "input": {}}\n', encoding="utf-8")
    with pytest.raises(ValueError, match="중복 id"):
        cli.load_golden(p)
