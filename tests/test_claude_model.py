"""Claude 어댑터 테스트 — 네트워크 없이 `messages.create`를 가짜로 바꿔 끼운다."""

from __future__ import annotations

import importlib.util
import json
from collections import Counter
from pathlib import Path
from typing import Any

import pytest

anthropic = pytest.importorskip("anthropic")
httpx2 = pytest.importorskip("httpx2")

from anthropic.types import Message  # noqa: E402

from examples.rewrite.claude_model import ClaudeRewriteModel  # noqa: E402
from examples.rewrite.domain import RewriteInput  # noqa: E402
from examples.rewrite.eval_claude import ClaudeRewriteEvalAdapter  # noqa: E402
from examples.rewrite.facts import extract_facts  # noqa: E402
from examples.rewrite.model import RewriteRequest  # noqa: E402
from examples.rewrite.spec import RewriteDeps, generate, prepare  # noqa: E402
from harness.spec import ModelUnavailable  # noqa: E402

GOLDEN = Path(__file__).resolve().parents[1] / "evals" / "golden"
_REQ = httpx2.Request("POST", "https://api.anthropic.com/v1/messages")


def _message(
    content: list[dict[str, Any]],
    stop_reason: str = "end_turn",
    stop_details: dict[str, Any] | None = None,
) -> Message:
    return Message.model_validate(
        {
            "id": "msg_test",
            "type": "message",
            "role": "assistant",
            "model": "claude-haiku-5-5",
            "content": content,
            "stop_reason": stop_reason,
            "stop_sequence": None,
            "stop_details": stop_details,
            "usage": {"input_tokens": 120, "output_tokens": 80},
        }
    )


class FakeCreate:
    """`messages.create` 대역. 받은 인자를 기록하고 정해진 응답(또는 예외)을 돌려준다."""

    def __init__(self, result: Message | Exception) -> None:
        self.result = result
        self.kwargs: list[dict[str, Any]] = []

    async def __call__(self, **kwargs: Any) -> Message:
        self.kwargs.append(kwargs)
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


def _request(prompt: str = "지시문") -> RewriteRequest:
    return RewriteRequest(
        prompt=prompt, draft="초안", recipient="친구", formality="casual", facts=["3시"]
    )


def _status_error(cls: type[Any], status: int) -> Exception:
    exc: Exception = cls("err", response=httpx2.Response(status, request=_REQ), body=None)
    return exc


# ── 요청 모양 ─────────────────────────────────────────────────────────


async def test_sends_only_prompt_with_model_and_effort() -> None:
    fake = FakeCreate(_message([{"type": "text", "text": "결과"}]))
    model = ClaudeRewriteModel(create=fake, model="claude-opus-5-5", effort="low")
    await model.complete(_request("프롬프트 본문"))

    (kw,) = fake.kwargs
    assert kw["model"] == "claude-opus-5-5"
    assert kw["output_config"] == {"effort": "low"}
    assert kw["messages"] == [{"role": "user", "content": "프롬프트 본문"}]
    # 현재 모델이 거부하는 샘플링 인자·결과를 섞는 fallback은 보내지 않는다
    assert not {"temperature", "top_p", "top_k", "fallbacks", "thinking"} & kw.keys()
    assert model.calls == 1


# ── 응답 매핑 ─────────────────────────────────────────────────────────


async def test_joins_text_blocks_skips_others_and_counts_tokens() -> None:
    content = [
        {"type": "thinking", "thinking": "", "signature": "sig"},
        {"type": "text", "text": "  안녕하세요. "},
        {"type": "text", "text": "3시에 봬요.  "},
    ]
    model = ClaudeRewriteModel(create=FakeCreate(_message(content)))
    reply = await model.complete(_request())
    assert reply.text == "안녕하세요. 3시에 봬요."
    assert reply.refused is False
    assert reply.tokens == 200


async def test_refusal_maps_to_refused_with_category() -> None:
    msg = _message(
        [],
        stop_reason="refusal",
        stop_details={"type": "refusal", "category": "cyber", "explanation": "x"},
    )
    reply = await ClaudeRewriteModel(create=FakeCreate(msg)).complete(_request())
    assert reply.refused is True
    assert reply.detail == "refusal:cyber"
    assert reply.text == ""


async def test_refusal_without_details() -> None:
    msg = _message([], stop_reason="refusal")
    reply = await ClaudeRewriteModel(create=FakeCreate(msg)).complete(_request())
    assert reply.refused is True
    assert reply.detail == "refusal:None"


# ── 오류 매핑 (fail-closed) ───────────────────────────────────────────


@pytest.mark.parametrize(
    "exc",
    [
        anthropic.APIConnectionError(request=_REQ),
        anthropic.APITimeoutError(request=_REQ),
        _status_error(anthropic.RateLimitError, 429),
        _status_error(anthropic.InternalServerError, 500),
        _status_error(anthropic.InternalServerError, 529),
    ],
    ids=["connection", "timeout", "429", "500", "529"],
)
async def test_transient_errors_become_model_unavailable(exc: Exception) -> None:
    model = ClaudeRewriteModel(create=FakeCreate(exc))
    with pytest.raises(ModelUnavailable):
        await model.complete(_request())


@pytest.mark.parametrize(
    ("cls", "status"),
    [
        (anthropic.BadRequestError, 400),
        (anthropic.AuthenticationError, 401),
        (anthropic.NotFoundError, 404),
    ],
)
async def test_config_errors_are_not_hidden(cls: type[Any], status: int) -> None:
    model = ClaudeRewriteModel(create=FakeCreate(_status_error(cls, status)))
    with pytest.raises(cls):
        await model.complete(_request())


# ── 하네스 spec과의 연결 ───────────────────────────────────────────────


async def test_spec_generate_uses_claude_reply() -> None:
    fake = FakeCreate(_message([{"type": "text", "text": "내일 오후 3시에 봬요."}]))
    deps = RewriteDeps(model=ClaudeRewriteModel(create=fake))
    ctx = await prepare(RewriteInput("내일 오후 3시에 보자", "친구", "polite"), deps)
    outcome = await generate(ctx, [], deps)
    assert outcome.output is not None
    assert outcome.output.text == "내일 오후 3시에 봬요."
    assert fake.kwargs[0]["messages"][0]["content"] == ctx.prompt


async def test_spec_generate_maps_unavailable() -> None:
    deps = RewriteDeps(
        model=ClaudeRewriteModel(create=FakeCreate(anthropic.APIConnectionError(request=_REQ)))
    )
    ctx = await prepare(RewriteInput("내일 3시에 보자", "친구", "polite"), deps)
    outcome = await generate(ctx, [], deps)
    assert outcome.output is None


# ── 환경 변수 ─────────────────────────────────────────────────────────


def test_from_env_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    monkeypatch.delenv("REWRITE_MODEL", raising=False)
    monkeypatch.delenv("REWRITE_EFFORT", raising=False)
    model = ClaudeRewriteModel.from_env()
    assert (model.model, model.effort) == ("claude-haiku-5-5", "low")


def test_from_env_rejects_unknown_effort(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    monkeypatch.setenv("REWRITE_EFFORT", "turbo")
    with pytest.raises(ValueError, match="REWRITE_EFFORT"):
        ClaudeRewriteModel.from_env()


def test_eval_adapter_builds_model_once_and_lazily(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    monkeypatch.setenv("REWRITE_MODEL", "claude-opus-5-5")
    adapter = ClaudeRewriteEvalAdapter()
    a, b = adapter.make_deps(1), adapter.make_deps(2)
    assert a.model is b.model
    assert isinstance(a.model, ClaudeRewriteModel)
    assert a.model.model == "claude-opus-5-5"


# ── 골든셋 60건과 dev/holdout 분할 ──────────────────────────────────────


def _read(name: str) -> list[dict[str, Any]]:
    lines = (GOLDEN / name).read_text(encoding="utf-8").splitlines()
    return [json.loads(line) for line in lines if line.strip()]


def test_extra_golden_cases_are_well_formed() -> None:
    cases = _read("rewrite_extra.jsonl")
    assert len(cases) == 30
    for case in cases:
        draft = case["input"]["draft"]
        assert case["must_keep"], case["id"]
        for s in case["must_keep"]:
            assert s in draft, (case["id"], s)
            # 런타임 검증기도 이 사실을 보존 대상으로 잡아야 루프가 고칠 수 있다
            assert any(s in f or f in s for f in extract_facts(draft)), (case["id"], s)
        if case["input"]["formality"] != "casual":
            for s in case["must_not_contain"]:
                assert s in draft, (case["id"], s)  # 초안 말투가 그대로 남으면 실패


def test_split_is_disjoint_complete_and_balanced() -> None:
    every = _read("rewrite.jsonl") + _read("rewrite_extra.jsonl")
    dev, holdout = _read("rewrite_dev.jsonl"), _read("rewrite_holdout.jsonl")
    dev_ids, hold_ids = {c["id"] for c in dev}, {c["id"] for c in holdout}
    assert not dev_ids & hold_ids
    assert dev_ids | hold_ids == {c["id"] for c in every}
    assert len(dev) == len(holdout) == 30

    def mix(cases: list[dict[str, Any]]) -> Counter[str]:
        return Counter(c["input"]["formality"] for c in cases)

    for formality in ("casual", "polite", "formal"):
        assert abs(mix(dev)[formality] - mix(holdout)[formality]) <= 1, formality


# ── 어려운 골든셋 40건 (docs/decisions.md 2026-12-03 rewrite_hard) ─────────────

HARD_TYPES = ("long", "similar", "down", "slang", "condition")


def _split_module() -> Any:
    spec = importlib.util.spec_from_file_location("split_golden", GOLDEN.parent / "split_golden.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_hard_golden_cases_are_well_formed() -> None:
    cases = _read("rewrite_hard.jsonl")
    assert Counter(c["type"] for c in cases) == dict.fromkeys(HARD_TYPES, 8)
    assert len({c["id"] for c in cases}) == 40
    for case in cases:
        draft, formality = case["input"]["draft"], case["input"]["formality"]
        assert case["must_keep"] and case["must_not_contain"], case["id"]
        for keep in case["must_keep"]:
            if isinstance(keep, list):  # 동의어 묶음: 첫 항목이 초안의 원래 단어
                assert case["type"] == "condition", case["id"]
                assert len(keep) == len(set(keep)) >= 2, (case["id"], keep)
                keep = keep[0]
            assert keep in draft, (case["id"], keep)
        # 초안에 있는 말투가 남으면 실패하는 라벨. 반말 목표는 격식 표지("습니다" 등)를
        # 금지어로 쓰므로 초안이 반말일 때만 예외다 (격식 낮추기 유형은 초안에 표지가 있어야 한다).
        # 완곡 표현은 초안에 없는 금지어다 — 고객·업무 대상 condition만 (decisions 2026-12-03)
        if formality != "casual" or case["type"] == "down":
            for s in case["must_not_contain"]:
                if s in HEDGES:
                    assert case["type"] == "condition", case["id"]
                    assert case["input"]["recipient"] in HEDGE_RECIPIENTS, case["id"]
                    continue
                assert s in draft, (case["id"], s)


HEDGES = ("어렵", "어려우", "것 같")
HEDGE_RECIPIENTS = ("고객", "팀원들", "고객사 담당자")


def test_hedge_ban_covers_business_recipients() -> None:
    """고객·업무 대상 condition 케이스는 모두 완곡 금지, 그 외에는 없다."""
    for case in _read("rewrite_hard.jsonl"):
        banned = set(HEDGES) <= set(case["must_not_contain"])
        business = case["type"] == "condition" and case["input"]["recipient"] in HEDGE_RECIPIENTS
        assert banned == business, case["id"]


def test_hard_long_cases_have_many_facts() -> None:
    for case in _read("rewrite_hard.jsonl"):
        if case["type"] == "long":
            assert len(case["must_keep"]) >= 6, case["id"]


def test_hard_split_is_balanced_by_type() -> None:
    dev, holdout = _read("rewrite_hard_dev.jsonl"), _read("rewrite_hard_holdout.jsonl")
    assert len(dev) == len(holdout) == 20
    assert not {c["id"] for c in dev} & {c["id"] for c in holdout}
    for t in HARD_TYPES:
        assert sum(c["type"] == t for c in dev) == 4, t
        assert sum(c["type"] == t for c in holdout) == 4, t


def test_split_files_match_script() -> None:
    """파일이 스크립트 결과와 같다 — 기본 세트 분할 순서가 바뀌면 이미 잰 baseline과 어긋난다."""
    mod = _split_module()
    for sources, stratum, order, dev_name, holdout_name in mod.SPLITS:
        dev, holdout = mod.split([c for n in sources for c in _read(n)], stratum, order)
        assert [c["id"] for c in dev] == [c["id"] for c in _read(dev_name)], dev_name
        assert [c["id"] for c in holdout] == [c["id"] for c in _read(holdout_name)], holdout_name


def test_split_rejects_unknown_stratum() -> None:
    mod = _split_module()
    with pytest.raises(ValueError, match="order에 없는"):
        mod.split([{"id": "x", "type": "new"}], mod.by_type, HARD_TYPES)
