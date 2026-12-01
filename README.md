# agent-harness

LLM 기능을 붙일 때마다 다시 짜던 "검증 → 재시도 → 사람 승인 → 안전한 대체 결과" 흐름을 하나로 묶은 LangGraph 템플릿입니다.

## Overview

Persona_ize(메시지 첨삭)와 직구곰(구매대행 CS 응대)을 만들면서 같은 질문을 두 번 풀었습니다. 모델 출력을 어떻게 검증하고, 실패하면 몇 번 다시 하고, 끝내 안 되면 무엇을 내보내고, 사람 승인은 어디서 받을지입니다. 이 흐름은 하네스가 맡고, 각 프로젝트는 "무엇이 올바른 출력인가"만 정의하도록 나눴습니다. 같은 하네스 코드로 두 서비스를 돌리고, 검증기와 안전장치만 바꿔 끼웁니다.

| | |
| --- | --- |
| 기간 | 2026.11 |
| 팀 | 개인 |
| 결과 | pytest 185개, 두 예제(첨삭·CS)에 대한 조건별 평가 |

## Features

- **공통 루프**: 생성 → 검증 → 실패 시 재생성 → 그래도 실패하면 안전한 대체 결과(fallback)
- **사람 승인**: 환불처럼 위험한 건은 LangGraph `interrupt`로 멈추고, 프로세스를 다시 띄워도 SQLite에서 이어서 승인받습니다.
- **한 번만 실행되는 부수효과**: 답변 발송 같은 실제 행동은 마지막 단계에서 멱등 키로 정확히 한 번만 일어납니다.
- **설정 검사**: 승인은 켰는데 저장을 끈 것처럼 말이 안 되는 조합은 실행 전에 거부합니다.
- **평가 CLI**: `harness eval`로 같은 골든셋을 조건별(루프 끔 / 켬 / 검증기 끔)로 돌려 비교합니다.

## Tech Stack

| 영역 | 사용 기술 |
| --- | --- |
| Core | Python 3.12, LangGraph 1.2 (`interrupt`, 체크포인터, `Runtime` 컨텍스트) |
| Storage | langgraph-checkpoint-sqlite / -postgres (필요한 spec만 선택 설치) |
| Tooling | uv, pytest, ruff, mypy (strict) |

특정 모델 SDK에 묶이지 않습니다. 원본 프로젝트가 각각 Claude와 Gemini를 써서, 모델 호출은 각 spec이 구현합니다.

## Getting Started

API 키 없이 돌아갑니다. 모델은 결정적 시뮬레이션이고, 주문 데이터는 가상입니다.

```bash
uv sync
uv run pytest -q                          # 185 passed
uv run python -m examples.cs_reply.demo   # 승인 대기 → 프로세스 재시작 → 재개
```

데모 출력 일부입니다.

```text
2) 프로세스 재시작 — 새 Harness가 같은 sqlite 파일에서 승인 대기를 이어 간다
  [refund] 담당자 결정: Reject
  [refund] ↩️ fallback 시도 2회 (1:wrong_fact:status:배송중,promise:100% 보장,promise:보장합니다 → 2:통과)  fail=rejected:refund_policy  발송=False
  [claim ] 담당자 결정: Approve
  [claim ] ✅ ok       시도 1회 (1:통과)  fail=None  발송=True

3) 발송함: 2건, 중복 차단 0건
```

환불 문의의 첫 답변은 배송 상태를 틀리고 "100% 보장"까지 약속했습니다. 검증기가 막아 다시 썼고, 통과한 답도 담당자가 거절해서 결국 아무것도 발송되지 않았습니다.

## Architecture

```mermaid
flowchart LR
  S((START)) --> P[prepare]
  P --> G[generate]
  G -- 응답 --> V[validate]
  G -- 장애 / 기회 없음 --> F[fallback]
  V -- 실패 + 기회 남음 --> G
  V -- 실패 / 기회 없음 --> F
  V -- 통과 + 승인 필요 --> A[approve<br/>interrupt]
  V -- 통과 --> Z[finalize<br/>commit 1회]
  A -- Approve --> Z
  A -- Edit --> V
  A -- Reject / timeout --> F
  Z --> E((END))
  F --> E
```

프로젝트는 [`HarnessSpec`](src/harness/spec.py) 하나를 채워서 붙입니다. 두 예제가 바꿔 끼운 부분은 이렇습니다.

| 자리 | 첨삭 (Persona_ize) | CS 응대 (직구곰) |
| --- | --- | --- |
| validate | 원문의 숫자·날짜·금액·이름이 남았나 | 주문 사실이 저장소와 맞나, 환불·보상 약속 문구가 없나 |
| fallback | 원문 그대로 | 담당자 인계 안내 (아무것도 약속하지 않음) |
| approval | 없음 | 환불·클레임만 |
| commit | 없음 | 답변 발송 (멱등 키) |
| persistence | 저장 안 함 (개인 메시지) | SQLite (승인까지 며칠 걸려도 재개) |

## Design Decisions

**1. 다음 단계는 모델이 아니라 상태가 정합니다.**
에이전트가 스스로 "다시 할지, 넘길지"를 고르게 하면 유연하지만, 같은 입력에 다른 경로를 타서 테스트할 수 없습니다. 라우팅은 상태만 보는 순수 함수로 두었습니다. 대신 모델이 상황을 보고 경로를 바꾸는 식의 자율성은 포기했습니다.

**2. 애매하면 닫힙니다(fail-closed).**
모델 장애나 검증기 예외가 나면 재시도하지 않고 바로 fallback으로 갑니다. 일시적 장애라면 재시도로 살릴 수 있는 경우도 버리게 되지만, 검증기가 깨진 상태에서 출력을 내보내는 것보다 낫다고 판단했습니다.

**3. 직구곰에는 발주가 아니라 CS 응대에 붙였습니다.**
처음엔 "마진 검사 → 발주 전 승인"에 붙이려 했습니다. 하지만 직구곰은 돈이 오가는 구간을 일반 코드로 처리하는 게 핵심이라, 거기에 LLM 루프를 넣으면 원칙과 충돌합니다. 하네스는 LLM이 판단하는 구간에만 쓴다는 경계를 정했습니다.

## Evaluation

골든셋 30건을 조건마다 3회씩 돌렸습니다. 채점은 런타임 검증기가 아니라 골든셋에 따로 붙인 라벨(`must_keep`, `forbidden`, `expect_handoff`)로 합니다. 같은 검증기로 채점하면 "검증이 실패를 줄였다"가 순환 논리가 되기 때문입니다.

| 예제 | 지표 | 루프 끔 | **루프 켬 (재생성 1회)** | 검증기 끔 |
| --- | --- | --- | --- | --- |
| 첨삭 | 쓸 수 있는 결과 | 51.1% | **76.7%** | 52.2% |
| 첨삭 | 잘못된 결과가 나감 | 1.1% | 4.4% | 46.7% |
| CS | 쓸 수 있는 결과 | 37.8% | **64.4%** | 54.4% |
| CS | 잘못된 결과가 나감 | 0.0% | 0.0% | 24.4% |

- 검증기를 끄면 잘못된 결과가 첨삭 46.7%, CS 24.4% 그대로 나갑니다.
- 첨삭에서 루프를 켰을 때 남는 4.4%는 검증기가 사실만 보고 말투는 못 보기 때문입니다. 알고 남겨 둔 한계입니다.
- 합성 데이터와 시뮬레이션 모델 위의 수치라 절대 성능이 아니라 조건 간 비교로만 봐야 합니다.

```bash
uv run harness eval --spec examples.rewrite.eval:ADAPTER --golden evals/golden/rewrite.jsonl --conditions loop_off,loop_on,validator_off --repeat 3
```

## Testing

- pytest 185개, 모델 호출 없이 결정적으로 돕니다.
- `LANGGRAPH_STRICT_MSGPACK=true`(엄격 직렬화 모드)에서도 185개 모두 통과합니다.
- 다른 프로젝트가 자기 spec을 검사할 수 있게 `assert_spec_contract(spec)`를 제공합니다. 모든 경로 실행, 체크포인트 직렬화 왕복, fallback 무예외, 설정 조합을 한 줄로 확인합니다.

통합 후 리뷰에서 찾은 문제 하나를 회귀 테스트로 막았습니다. 같은 `thread_id`로 `run()`을 두 번 부르면 시도 번호가 0부터 다시 세어져 발송이 두 번 나갔습니다. 지금은 체크포인트가 있는 `thread_id`의 재실행을 거부하고, 재개는 `resume` · `expire` · `retry_commit`으로만 합니다.

## Documentation

- [설계](docs/design.md) · [결정 기록](docs/decisions.md)
