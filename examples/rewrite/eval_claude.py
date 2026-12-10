"""실모델(Claude) 평가 어댑터. 러너가 `examples.rewrite.eval_claude:ADAPTER`로 불러 쓴다.

spec·oracle·입력 해석은 `examples.rewrite.eval`과 같고, 모델만 Claude로 바꾼다.
seed는 쓰지 않는다(실모델은 결과를 고정할 수 없다). 모델 객체 하나를 모든 행이 함께 쓴다.

    uv run --extra claude --env-file .env harness eval \\
        --spec examples.rewrite.eval_claude:ADAPTER --golden evals/golden/rewrite_dev.jsonl \\
        --conditions loop_off,loop_on,validator_off --repeat 3 \\
        --out evals/results/rewrite-haiku-dev.csv

비용이 드는 실행이다. 먼저 `--limit`으로 소량을 돌려 토큰을 확인한다.
"""

from __future__ import annotations

from examples.rewrite.claude_model import ClaudeRewriteModel
from examples.rewrite.eval import RewriteEvalAdapter
from examples.rewrite.spec import RewriteDeps


class ClaudeRewriteEvalAdapter(RewriteEvalAdapter):
    def __init__(self) -> None:
        self._model: ClaudeRewriteModel | None = None

    def make_deps(self, seed: int) -> RewriteDeps:
        if self._model is None:  # 첫 행에서 만든다 (import만 해도 키를 요구하지 않게)
            self._model = ClaudeRewriteModel.from_env()
        return RewriteDeps(model=self._model)


ADAPTER = ClaudeRewriteEvalAdapter()
