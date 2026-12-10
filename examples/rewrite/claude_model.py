"""실제 Claude 모델로 `RewriteModel`을 구현한다 (docs/decisions.md 2026-12-03).

- 보내는 것은 `request.prompt` 하나뿐이다. 시뮬레이션이 쓰던 구조화 필드(facts·hints)는 쓰지 않는다
  → 프롬프트를 고치면 결과가 실제로 바뀐다 (하네스 개선 실험의 전제).
- temperature는 보내지 않는다. 현재 모델은 받지 않는다(400).
  편차는 평가 반복(--repeat)으로 흡수한다.
- 서버 측 refusal fallback은 쓰지 않는다. 다른 모델 결과가 섞이면 모델 간 비교가 무너진다.
- 오류 매핑 (fail-closed):
  - 거절(stop_reason == "refusal") → `RewriteReply(refused=True)`
  - 일시 장애(연결·타임아웃·429·5xx, SDK 재시도 후에도 실패) → `ModelUnavailable`
  - 그 밖의 4xx(잘못된 요청·인증·모델 이름)는 설정 버그라 숨기지 않고 그대로 올린다.
"""

from __future__ import annotations

import os
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Literal

import anthropic
from anthropic.types import Message, MessageParam, OutputConfigParam

from examples.rewrite.model import RewriteReply, RewriteRequest
from harness.spec import ModelUnavailable

Effort = Literal["low", "medium", "high", "xhigh", "max"]
EFFORTS: tuple[Effort, ...] = ("low", "medium", "high", "xhigh", "max")

DEFAULT_MODEL = "claude-haiku-5-5"
DEFAULT_EFFORT: Effort = "low"
DEFAULT_MAX_TOKENS = 4096

type CreateMessage = Callable[..., Awaitable[Message]]


@dataclass
class ClaudeRewriteModel:
    """`RewriteModel` 구현. `create`는 `AsyncAnthropic().messages.create` (테스트에서는 가짜)."""

    create: CreateMessage
    model: str = DEFAULT_MODEL
    effort: Effort = DEFAULT_EFFORT
    max_tokens: int = DEFAULT_MAX_TOKENS
    calls: int = field(default=0)

    @classmethod
    def from_env(cls) -> ClaudeRewriteModel:
        """환경 변수로 만든다. 인증은 SDK 기본 순서(ANTHROPIC_API_KEY 등)를 따른다.

        - REWRITE_MODEL (기본 claude-haiku-5-5)
        - REWRITE_EFFORT (기본 low)
        """
        effort = os.environ.get("REWRITE_EFFORT", DEFAULT_EFFORT)
        if effort not in EFFORTS:
            raise ValueError(f"REWRITE_EFFORT는 {', '.join(EFFORTS)} 중 하나: {effort!r}")
        client = anthropic.AsyncAnthropic()
        return cls(
            create=client.messages.create,
            model=os.environ.get("REWRITE_MODEL", DEFAULT_MODEL),
            effort=effort,
        )

    async def complete(self, request: RewriteRequest) -> RewriteReply:
        self.calls += 1
        messages: list[MessageParam] = [{"role": "user", "content": request.prompt}]
        output_config: OutputConfigParam = {"effort": self.effort}
        try:
            response = await self.create(
                model=self.model,
                max_tokens=self.max_tokens,
                output_config=output_config,
                messages=messages,
            )
        except anthropic.APIConnectionError as e:  # APITimeoutError 포함
            raise ModelUnavailable(f"connection: {type(e).__name__}") from e
        except anthropic.RateLimitError as e:
            raise ModelUnavailable("rate_limited") from e
        except anthropic.InternalServerError as e:  # 5xx
            raise ModelUnavailable(f"server_error:{e.status_code}") from e

        tokens = response.usage.input_tokens + response.usage.output_tokens
        if response.stop_reason == "refusal":
            category = response.stop_details.category if response.stop_details else None
            return RewriteReply(refused=True, detail=f"refusal:{category}", tokens=tokens)
        text = "".join(block.text for block in response.content if block.type == "text")
        return RewriteReply(text=text.strip(), tokens=tokens)
