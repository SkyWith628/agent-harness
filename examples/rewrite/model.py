"""첨삭 모델 자리 — Protocol 하나와 결정적 시뮬레이션 모델.

네트워크를 쓰지 않는다. 실제 모델(예: Anthropic Messages API)은 `RewriteModel`을 구현하는 클래스를
하나 더 만들어 `RewriteDeps(model=...)`로 넘기면 된다. 그 구현은 `request.prompt`만 보내고, 거절은
`RewriteReply(refused=True)`, 장애(타임아웃·5xx)는 `ModelUnavailable`로 바꾸면 된다. (이번 범위 밖)
"""

from __future__ import annotations

import random
import re
from dataclasses import dataclass, field
from typing import Protocol

from examples.rewrite.domain import Formality
from harness.spec import ModelUnavailable


@dataclass(frozen=True)
class RewriteRequest:
    """모델 호출 한 번의 입력. 실제 모델은 prompt만 쓰고, 시뮬레이션은 구조화 필드를 쓴다."""

    prompt: str
    draft: str
    recipient: str
    formality: Formality
    facts: list[str] = field(default_factory=list)
    hints: list[str] = field(default_factory=list)  # 재시도 때 직전 시도에서 빠진 사실
    attempt: int = 1


@dataclass(frozen=True)
class RewriteReply:
    text: str = ""
    refused: bool = False
    detail: str = ""
    tokens: int = 0


class RewriteModel(Protocol):
    async def complete(self, request: RewriteRequest) -> RewriteReply:
        """장애면 `ModelUnavailable`을 던진다."""
        ...


# ── 격식 변환 규칙 (시뮬레이션용, 문장 끝 어미만 바꾼다) ─────────────────

# 반말 어미 → (해요체, 합쇼체). 긴 어미부터 맞춘다.
_ENDINGS: dict[str, tuple[str, str]] = {
    "보자": ("봬요", "뵙겠습니다"),
    "하자": ("해요", "하시죠"),
    "먹자": ("먹어요", "드시죠"),
    "보낼게": ("보낼게요", "보내겠습니다"),
    "올릴게": ("올릴게요", "올리겠습니다"),
    "할게": ("할게요", "하겠습니다"),
    "갈게": ("갈게요", "가겠습니다"),
    "둘게": ("둘게요", "두겠습니다"),
    "쓸게": ("쓸게요", "쓰겠습니다"),
    "열게": ("열게요", "열겠습니다"),
    "낼게": ("낼게요", "내겠습니다"),
    "줄게": ("드릴게요", "드리겠습니다"),
    "걸려": ("걸려요", "걸립니다"),
    "거야": ("거예요", "것입니다"),
    "이야": ("이에요", "입니다"),
    "줘": ("주세요", "주시기 바랍니다"),
    "돼": ("돼요", "됩니다"),
    "해": ("해요", "합니다"),
    "래": ("래요", "라고 합니다"),
    "야": ("예요", "입니다"),
    "어": ("어요", "습니다"),
    "아": ("아요", "습니다"),
}
_ENDING_KEYS = sorted(_ENDINGS, key=len, reverse=True)
_SLANG = re.compile(r"\s*[ㅋㅎㅠㅜ]{2,}")
_SENTENCE = re.compile(r"(?<=[.!?])\s+")


def _convert_ending(sentence: str, formality: Formality) -> str:
    m = re.match(r"^(.*?)([.!?]*)$", sentence, flags=re.S)
    assert m is not None
    body, punct = m.group(1), m.group(2)
    for key in _ENDING_KEYS:
        if body.endswith(key):
            polite, formal = _ENDINGS[key]
            repl = polite if formality == "polite" else formal
            if punct.startswith("?") and repl.endswith("니다"):  # 의문문: 합니다? → 합니까?
                repl = repl[:-2] + "니까"
            body = body[: -len(key)] + repl
            break
    return body + (punct or ".")


def apply_formality(draft: str, formality: Formality) -> str:
    """초안을 목표 격식으로 옮긴다. casual이면 그대로. 사실이 들어 있는 부분은 건드리지 않는다."""
    if formality == "casual":
        return draft
    text = _SLANG.sub("", draft).strip()
    sentences = [s for s in _SENTENCE.split(text) if s]
    body = " ".join(_convert_ending(s, formality) for s in sentences)
    if formality == "formal":
        return f"안녕하십니까. {body} 감사합니다."
    return body


def _alter(fact: str) -> str | None:
    """첫 숫자를 하나 올린 값 (숫자가 없으면 None)."""
    m = re.search(r"\d", fact)
    if m is None:
        return None
    d = str((int(m.group()) + 1) % 10)
    return fact[: m.start()] + d + fact[m.end() :]


@dataclass
class SimulatedRewriteModel:
    """결정적 가짜 첨삭 모델. 같은 (seed, attempt, 요청)이면 항상 같은 결과다.

    - p_unavailable: 장애 (`ModelUnavailable`)
    - p_refusal: 거절
    - p_drop_fact: 사실 하나마다 빠뜨리거나(숫자 없는 사실) 숫자를 바꿀 확률
    - p_tone_slip: 격식 변환을 빼먹고 초안 말투(ㅋㅋ·반말 어미)를 그대로 둘 확률.
      런타임 검증(사실 보존)은 이것을 못 잡고, 평가 oracle(must_not_contain)만 잡는다.
    - hint_factor: 재시도 힌트로 받은 사실은 p_drop_fact × hint_factor로만 틀린다 (루프 효과)
    """

    seed: int = 0
    p_drop_fact: float = 0.2
    p_refusal: float = 0.05
    p_unavailable: float = 0.02
    p_tone_slip: float = 0.1
    hint_factor: float = 0.1
    calls: int = 0  # 호출 횟수 (테스트 관찰용)

    async def complete(self, request: RewriteRequest) -> RewriteReply:
        self.calls += 1
        # seed·attempt를 문자열로 묶는다 (정수 합이면 seed=1·attempt=2와 seed=2·attempt=1이 겹친다)
        rng = random.Random(f"{self.seed}:{request.attempt}")
        if rng.random() < self.p_unavailable:
            raise ModelUnavailable("simulated outage")
        tokens = (len(request.prompt) + len(request.draft)) // 2
        if rng.random() < self.p_refusal:
            return RewriteReply(refused=True, detail="simulated refusal", tokens=tokens)

        slip = rng.random() < self.p_tone_slip
        text = request.draft if slip else apply_formality(request.draft, request.formality)

        hinted = set(request.hints)
        for fact in request.facts:
            p = self.p_drop_fact * (self.hint_factor if fact in hinted else 1.0)
            if rng.random() >= p:
                continue
            altered = _alter(fact)
            text = text.replace(fact, altered if altered is not None else "")
        text = re.sub(r" {2,}", " ", text).strip()
        return RewriteReply(text=text, tokens=tokens + len(text) // 2)
