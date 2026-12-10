# agent-harness
mode: work
> 생성 → 검증 → 재시도 → (사람 승인) → 완료/안전한 대체 결과를 공통 뼈대로 두고, 프로젝트마다 검증기·안전장치만 갈아 끼우는 LangGraph 하네스 템플릿. 포폴(AI 에이전트 개발자) 증거용.

## 목적 / 범위
- 목표: 같은 뼈대로 Persona_ize(첨삭)·직구곰(CS 응대) 두 사례가 돈다 + 조건별 평가 CSV로 "검증 루프 유무" 비교
- Non-goals: 모델이 다음 단계를 고르는 자율(ReAct) 루프, 멀티 에이전트, LangGraph Platform 배포, UI

## 스택
| 영역 | 기술 | 선택 이유 |
|---|---|---|
| 런타임 | Python 3.12 + uv | 원본 두 프로젝트와 같은 언어, 잠금 파일로 재현성 |
| 오케스트레이션 | LangGraph `>=1.2,<1.3` | Persona_ize가 1.2.21. interrupt·checkpointer API가 버전 민감해 마이너 고정 |
| 저장(선택) | langgraph-checkpoint-sqlite / -postgres | 승인 대기·재개가 필요한 spec만. extras로 분리 |
| 모델 | 제공자 무관(spec의 generate가 호출) | Persona=Anthropic, 직구곰=Gemini REST |

## 명령어
```bash
uv run pytest -q                 # 테스트 (모델 호출 없음, 가짜 모델)
uv run ruff check . && uv run ruff format --check .   # 린트
uv run mypy src                  # 타입 검사
uv run harness eval --spec examples.rewrite.eval:ADAPTER --golden evals/golden/rewrite.jsonl --conditions loop_off,loop_on,validator_off --repeat 3   # 평가 → evals/results/
```
턴 종료 전 자동 검증: `.claude/verify.json` (Docker에서 ruff·format·mypy, venv·uv 캐시는 named volume `agent-harness-venv`·`agent-harness-uv-cache`)

실모델 평가(Claude, 비용 발생 — `.env`에 키): `uv run --extra claude --env-file .env harness eval --spec examples.rewrite.eval_claude:ADAPTER --golden evals/golden/rewrite_dev.jsonl ...` (먼저 `--limit`으로 소량)

## 구조 (코드에서 안 보이는 것만)
- `docs/design.md`: 설계 원본. 코드와 다르면 설계를 먼저 고친다
- `examples/`: 적용 사례. 원본 레포를 import하지 않고 합성 데이터로 옮긴다

## 컨벤션 · 결정
- 갈림길은 상태만 보는 순수 함수. 모델이 라우팅하지 않는다
- state에는 직렬화되는 데이터만, 의존성(모델·DB·검색기)은 `Runtime.context`
- 부수효과는 `finalize`의 `commit` 한 곳, 멱등 키 필수
- 애매하면 닫힌다(fail-closed): 장애·검증기 예외 → fallback
- 결정 로그: `docs/decisions.md`

## 함정 / 제약
- interrupt 노드는 재개 시 처음부터 다시 실행된다 → approve 노드에 부수효과 금지
- interrupt는 checkpointer + thread_id 없이는 재개 불가 → 승인+저장없음 조합은 build 시 거부
- 평가 판정기(oracle)를 런타임 검증기와 같게 두면 순환 논리. oracle 통과율만 보면 안전 fallback이 섞여 루프 효과가 가려진다 → success·harmful로 본다
- 체크포인트 왕복 시 tuple → list. state 값에 tuple 쓰지 말 것. 사용자 타입은 `serde_types`에 등록(엄격 모드 `LANGGRAPH_STRICT_MSGPACK=true`로도 테스트)
- persona-ize는 공모전(2026-12) 중 — 그 레포는 건드리지 않는다
- 데스크탑(Windows)은 애플리케이션 제어 정책이 `.venv`·uv 빌드의 python.exe 실행을 막는다 → 검증은 Docker: `docker run --rm -v "<레포>:/app" -w /app -e UV_PROJECT_ENVIRONMENT=/venv ghcr.io/astral-sh/uv:python3.12-bookworm-slim sh -c "uv run pytest -q"`
- 하네스 개선 실험의 동결 파일(oracle·골든셋·runner·conditions·fallback·facts)은 편집기가 고치지 않는다 — docs/decisions.md 2026-12-03

## 현재 단계
- 지금: M1~M4 완료. 하네스 개선 실험 P0 진행 중(브랜치 `feat/claude-baseline`) — Claude 어댑터·골든셋 60건+어려운 40건 dev/holdout 완료, 테스트 209
- 다음: P0 기본 세트 no-go(Haiku loop_on 95.6%, 재시도 0회) → 어려운 세트 rewrite_hard 40건(dev 20 / holdout 20) 작성 완료 → dev baseline go(Haiku loop_on 83.3%, condition 3/12). condition 출력 확인 → 라벨 A안(동의어 묶음 + 고객·업무 대상 완곡 금지) 반영, 테스트 214. P1 2라운드까지 완료: Haiku loop_on hard 98.3% / 기본 98.9% (dev, 합계 148/150). P3 holdout 완료: Haiku loop_on hard 80.0→91.7%, 기본 96.7→100% (holdout 소진). 다음: 결과 정리(README) 또는 P2 자동화 여부 결정
