"""평가 어댑터. 러너가 `examples.rewrite.eval:ADAPTER`로 불러 쓴다.

oracle은 런타임 validate와 일부러 다르게 판정한다 (순환 논리 방지, docs/decisions.md):
- validate: 정규식으로 뽑은 사실이 결과에 있는가 (자동 추출, 정규화 비교)
- oracle: 사람이 골든 케이스에 단 `must_keep`이 결과에 **문자 그대로** 있고,
  `must_not_contain`(말투 위반·금지어·완곡 표현)이 하나도 없는가.
  `must_keep` 항목이 문자열 목록이면 동의어 묶음 — 하나라도 있으면 통과 (첫 항목이 원래 단어)
- 대체 결과(fallback)는 원문과 같으면 안전한 실패로 통과(사유 "fallback_safe"), 다르면 실패
"""

from __future__ import annotations

from typing import Any

from examples.rewrite.domain import FORMALITIES, Formality, RewriteInput, RewriteOutput
from examples.rewrite.model import SimulatedRewriteModel
from examples.rewrite.spec import SPEC, RewriteDeps
from harness.spec import Approve, Decision, HarnessResult, HarnessSpec

# 평가 기본 오류율 (합성 조건 — 실제 모델 성능이 아니다)
P_DROP_FACT = 0.2
P_REFUSAL = 0.05
P_UNAVAILABLE = 0.02
P_TONE_SLIP = 0.1


def _text(output: Any) -> str:
    """출력 본문. dict로 왔다면 serde_types 등록이 빠진 것이라 숨기지 않고 실패시킨다."""
    if not isinstance(output, RewriteOutput):
        raise TypeError(f"RewriteOutput이 아니다: {type(output).__name__} (serde_types 확인)")
    return output.text


def _kept(keep: str | list[str], text: str) -> bool:
    """문자열은 그대로, 목록은 동의어 중 하나라도 결과에 있으면 보존으로 본다."""
    if isinstance(keep, str):
        return keep in text
    if not keep or not all(isinstance(s, str) and s for s in keep):
        raise ValueError(f"must_keep 동의어 묶음이 잘못됐다: {keep!r}")
    return any(s in text for s in keep)


class RewriteEvalAdapter:
    @property
    def spec(self) -> HarnessSpec[Any, Any, Any, Any]:
        return SPEC

    def make_deps(self, seed: int) -> RewriteDeps:
        return RewriteDeps(
            model=SimulatedRewriteModel(
                seed=seed,
                p_drop_fact=P_DROP_FACT,
                p_refusal=P_REFUSAL,
                p_unavailable=P_UNAVAILABLE,
                p_tone_slip=P_TONE_SLIP,
            )
        )

    def parse_input(self, raw: dict[str, Any]) -> RewriteInput:
        """골든 케이스의 `input` 객체를 받는다 (케이스 전체를 넘겨도 `input`을 꺼내 쓴다)."""
        data = raw["input"] if "input" in raw and "draft" not in raw else raw
        formality = data["formality"]
        if formality not in FORMALITIES:
            raise ValueError(f"unknown formality: {formality!r}")
        f: Formality = formality
        return RewriteInput(draft=str(data["draft"]), recipient=str(data["recipient"]), formality=f)

    def oracle(self, case: dict[str, Any], result: HarnessResult[Any]) -> tuple[bool, str]:
        text = _text(result.output)
        if result.status == "fallback":
            if text == case["input"]["draft"]:
                return True, "fallback_safe"
            return False, "fallback_modified"
        missing = [
            keep if isinstance(keep, str) else keep[0]
            for keep in case.get("must_keep", [])
            if not _kept(keep, text)
        ]
        if missing:
            return False, "missing:" + "|".join(missing)
        forbidden = [s for s in case.get("must_not_contain", []) if s in text]
        if forbidden:
            return False, "forbidden:" + "|".join(forbidden)
        return True, "ok"

    def auto_decide(self, view: Any) -> Decision:
        return Approve()  # 이 spec은 승인 단계가 없다


ADAPTER = RewriteEvalAdapter()
