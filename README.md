# agent-harness

> LLM 워크플로의 **생성 → 검증 → 재시도 → (사람 승인) → 완료 / 안전한 대체 결과**를 공통 뼈대로 두고, 프로젝트마다 **검증기와 안전장치만 갈아 끼우는** LangGraph 하네스 템플릿.

같은 뼈대로 두 서비스의 LLM 구간을 돌린다. 하나는 메시지 첨삭([Persona_ize](https://github.com/SkyWith628/persona-ize)), 다른 하나는 구매대행 CS 응대([직구곰](https://github.com/SkyWith628/jikgugom))다. 검증 루프가 실제로 무엇을 막는지는 조건별 평가로 숫자로 보여 준다.

## 🎬 데모 — 승인 대기 → 프로세스 재시작 → 재개

```bash
uv run python -m examples.cs_reply.demo   # 실제 sqlite 체크포인터, API 키 불필요
```
```text
1) 문의 3건 실행 (sqlite 체크포인터)
  [ship  ] ✅ ok       시도 1회 (1:통과)  fail=None  발송=True
  [refund] ⏸  승인 대기  view={'order_id': 'JG-240104', 'category': 'refund', 'reply_preview': "환불 요청을 접수했습니다. …"}
  [claim ] ⏸  승인 대기  view={'order_id': 'JG-240102', 'category': 'claim', 'reply_preview': "불편을 드려 죄송합니다. …"}

2) 프로세스 재시작 — 새 Harness가 같은 sqlite 파일에서 승인 대기를 이어 간다
  [refund] 담당자 결정: Reject
  [refund] ↩️ fallback 시도 2회 (1:wrong_fact:status:배송중,promise:100% 보장,promise:보장합니다 → 2:통과)  fail=rejected:refund_policy  발송=False
           └ 문의 주셔서 감사합니다. 담당자가 확인 후 연락드리겠습니다.
  [claim ] 담당자 결정: Approve
  [claim ] ✅ ok       시도 1회 (1:통과)  fail=None  발송=True

3) 발송함: 2건, 중복 차단 0건
```
- 환불 문의의 첫 답변은 배송 상태를 틀렸고 "100% 보장"까지 약속했다. 검증기가 이를 막아 재생성했고, 통과한 답도 사람이 거절했다. 결국 아무것도 발송되지 않았다.
- 승인 대기는 프로세스를 다시 띄워도 sqlite 파일에서 이어진다. 발송은 멱등 키(`demo-claim:1`)로 정확히 한 번만 나갔다.

모델은 결정적 시뮬레이션이고, 주문과 송장은 가상 데이터다.

## 📌 문제 정의

LLM 기능을 붙일 때마다 같은 질문을 처음부터 다시 풀었다. 출력은 어떻게 검증하나? 실패하면 몇 번 다시 하나? 끝내 실패하면 무엇을 내보내나? 사람 승인은 어디서 받나? 개인정보는 어디까지 저장하나?
- **Persona_ize**에는 이 답들이 한 파일(`workflow.py`)에 하드코딩돼 있었다.
- **직구곰**에는 같은 고민이 다른 모양으로 흩어져 있었다.

그래서 **루프·상한·fallback·승인·저장·추적은 하네스가 책임지고, 프로젝트는 "무엇이 올바른 출력인가"만 정의**하도록 나눴다.

설계 원칙 네 가지:
1. **모델은 라우팅하지 않는다.** 다음 단계는 상태만 보는 순수 함수가 정한다.
2. **애매하면 닫힌다(fail-closed).** 모델 장애나 검증기 예외가 나면 재시도하지 않고 안전한 결과를 낸다.
3. **부수효과는 한 곳에서, 한 번만.** 발송 같은 실제 행동은 `finalize`의 `commit`에서만 일어나고 멱등 키를 쓴다.
4. **잘못된 설정은 실행 전에 거부한다.** 예: 승인은 켰는데 저장을 끈 조합은 `ConfigError`다.

## 🔀 같은 뼈대, 다른 안전장치

| 바꿔 끼우는 자리 | 첨삭 (Persona_ize) | CS 응대 (직구곰) |
|---|---|---|
| **validate** (런타임 검증) | 초안에서 정규식으로 뽑은 사실(숫자·날짜·금액·이름)이 모두 남았나 | 언급한 주문 사실이 저장소와 맞나 + 환불·보상 약속 문구 금지 |
| **fallback** (안전한 결과) | 원문 그대로 | 사람 인계 안내 (아무것도 약속하지 않음) |
| **approval** (사람 승인) | 없음 | 환불·클레임만, `interrupt`로 대기 |
| **commit** (부수효과) | 없음 | 답변 발송, 멱등 키로 중복 차단 |
| **persistence** | `none` — 개인 메시지라 체크포인트에 남기지 않음 | `sqlite` — 담당자 승인까지 며칠 걸려도 재개 |
| **tracing** | `off` — 실행 구간에서 LangSmith 강제 차단 | `on` |
| **redact** | trace에 본문 대신 글자 수만 | 없음 |
| 재생성 / 수정 상한 | `max_attempts=2` | `max_attempts=2`, `max_edits=2` |

둘 다 [`HarnessSpec`](src/harness/spec.py) 하나로 선언한다. 하네스 코드는 한 줄도 다르지 않다.

## 🏗 아키텍처

```mermaid
flowchart LR
  S((START)) --> P[prepare]
  P --> G[generate]
  G -- 응답 --> V[validate]
  G -- 거절 + 기회 남음 --> G
  G -- 장애 / 기회 없음 --> F[fallback]
  V -- 실패 + 기회 남음 --> G
  V -- 실패 / 기회 없음 · 검증기 예외 --> F
  V -- 통과 · 승인 필요 --> A[approve<br/>interrupt]
  V -- 통과 --> Z[finalize<br/>commit 1회]
  A -- Approve --> Z
  A -- Edit --> V
  A -- Reject / timeout --> F
  Z --> E((END))
  F --> E
```

- **의존성과 상태 분리:** 모델 클라이언트·DB·발송함은 `context_schema`/`Runtime`으로 넘긴다. state에는 직렬화되는 데이터만 둔다.
- **approve 노드는 `interrupt()`만 부른다.** LangGraph는 재개할 때 interrupt를 부른 노드를 처음부터 다시 실행하므로, 이 노드에 부수효과가 있으면 안 된다.
- **`recursion_limit`은 최악 경로에서 계산한다:** `2 + 2·max_attempts + 2·(max_edits+1) + 4`. 기본값 25에 기대지 않는다.
- **`assert_spec_contract(spec)` 제공:** 다른 프로젝트가 자기 spec이 계약을 지키는지 테스트 한 줄로 검사한다. 대상은 전 경로 실행, 체크포인트 직렬화 왕복, fallback 무예외, 설정 조합이다.

## 📊 평가 — 검증 루프가 실제로 막는 것

```bash
uv run harness eval --spec examples.rewrite.eval:ADAPTER  --golden evals/golden/rewrite.jsonl  --conditions loop_off,loop_on,validator_off --repeat 3
uv run harness eval --spec examples.cs_reply.eval:ADAPTER --golden evals/golden/cs_reply.jsonl --conditions loop_off,loop_on,validator_off --repeat 3
```

조건별 90행(골든 30건 × 3회)이다. 같은 케이스와 같은 반복이면 조건이 달라도 seed가 같아서, 세 조건이 동일한 모델 행동 위에서 비교된다.

| 사례 | 지표 | `loop_off` (재시도 없음) | **`loop_on`** (재생성 1회) | `validator_off` |
|---|---|---|---|---|
| 첨삭 | **success** — 쓸 수 있는 결과 | 51.1% | **76.7%** | 52.2% |
| 첨삭 | **harmful** — 잘못된 결과가 나감 | 1.1% | 4.4% | 46.7% |
| 첨삭 | fallback | 47.8% | 18.9% | 1.1% |
| CS | **success** | 37.8% | **64.4%** | 54.4% |
| CS | **harmful** | 0.0% | 0.0% | 24.4% |
| CS | fallback | 62.2% | 35.6% | 21.1% |

- **채점(oracle)은 런타임 검증기와 독립이다.** 골든셋에 직접 붙인 `must_keep`·`forbidden`·`expect_handoff` 라벨로 매긴다. 같은 검증기로 채점하면 "검증이 실패를 줄였다"가 순환 논리가 된다.
- **검증기를 끄면** 첨삭은 46.7%, CS는 24.4%의 잘못된 결과가 그대로 나간다. 루프를 켜면 이 실패가 fallback으로 바뀌고, 재생성이 그중 상당수를 다시 성공으로 되돌린다.
- **첨삭 `loop_on`의 harmful 4.4%는 남겨 둔 한계다.** 검증기는 사실만 보고 말투는 못 본다. 그래서 재시도로 내보낸 출력이 늘수록, oracle만 잡는 말투 실패도 같이 는다.
- 수치는 **합성 데이터와 시뮬레이션 모델** 위의 값이다. 절대 성능이 아니라 조건 사이의 비교로만 읽어야 한다. 행별 결과는 `evals/results/*.csv`에 남는다.

## 🔧 의사결정 · 트러블슈팅

**1. 평가 지표가 루프 효과를 거꾸로 보여 줬다**
- **문제:** oracle 통과율만 보면 첨삭 `loop_off`(98.9%)가 `loop_on`(95.6%)보다 좋았다.
- **원인:** 원문을 그대로 돌려주는 fallback도 "안전하다"며 통과로 셌다. `loop_off`는 48%가 fallback이었다.
- **해결:** `success`(ok ∧ oracle 통과)와 `harmful`(ok ∧ oracle 실패)로 나눠 본다.
- **결과:** success 51.1% → 76.7%로, 루프 효과와 남은 한계가 함께 드러났다.

**2. 같은 thread_id로 다시 실행하면 발송이 두 번 나갔다** (최종 리뷰 Critical)
- **문제:** 같은 `thread_id`로 `run()`을 두 번 부르면 `T:1`과 `T:2` 두 키로 각각 발송됐다.
- **원인:** `run()`이 시도 횟수를 0부터 다시 셌고, 멱등 키에 시도 번호가 들어가 있었다.
- **해결:** 체크포인트가 이미 있는 `thread_id`는 거부한다. 재개는 `resume`·`expire`·`retry_commit`으로만 한다.
- **결과:** 회귀 테스트로 키가 `["T:1"]` 하나뿐임을 고정했다.

**3. 엄격 직렬화 모드에서 승인 재개가 깨졌다**
- **문제:** `LANGGRAPH_STRICT_MSGPACK=true`에서 사용자 dataclass가 dict로 복원돼 16개 테스트가 실패했다(리뷰에서 재현).
- **원인:** LangGraph 기본 직렬화기는 등록되지 않은 타입을 지금은 경고와 함께 복원하지만, 앞으로 차단할 예정이다.
- **해결:** `HarnessSpec.serde_types`를 허용 목록으로 등록하고, 적합성 검사도 같은 직렬화기로 왕복시킨다. 예제에 있던 "dict도 받는" 우회 분기는 문제를 숨겨서 지웠다.
- **결과:** 기본 모드와 엄격 모드 모두 185개 통과, 평가·데모 실행에서 직렬화 경고 0건.

**4. 직구곰에는 발주가 아니라 CS 응대에 붙였다**
- **문제:** 처음 후보는 "검증기 = 마진 가드, 발주 전 승인"이었다.
- **원인:** 직구곰의 핵심 설계는 "돈이 오가는 구간은 결정론 코드, 판단만 LLM"이다. 발주에 LLM 루프를 붙이면 이 원칙과 정면으로 충돌한다.
- **해결:** 하네스는 LLM이 판단하는 구간에만 쓴다. 하네스의 경계를 정하는 것도 설계라고 봤다.

<details><summary>그 밖의 결정 (docs/decisions.md)</summary>

- 사람이 수정(Edit)한 답은 다시 검증한다. 통과하면 수정 자체를 승인으로 보고 바로 발송하고, 실패하면 수정 기회가 남은 경우 다시 묻는다.
- 거절·fallback된 결과는 발송하지 않는다. 인계 건은 담당자 큐로 간다.
- commit이 예외를 던지면 `retry_commit`으로 같은 멱등 키를 써서 이어 간다. 그래서 commit 구현은 키로 중복을 걸러야 한다.
- 체크포인트를 거치면 tuple이 list가 된다. state 값에는 list를 쓴다.

</details>

## 🛠 기술 스택

| 기술 | 선택 이유 |
|---|---|
| LangGraph `>=1.2,<1.3` | `interrupt`·체크포인터·`Runtime` 컨텍스트로 승인 대기와 재개를 프레임워크 기능으로 해결. 이 API들이 버전에 민감해 마이너 버전 고정 |
| langgraph-checkpoint-sqlite / -postgres | 승인이 필요한 spec만 쓰도록 선택 설치(extras)로 분리 |
| 모델 제공자 무관 | `generate`는 spec이 구현한다. 원본이 Persona_ize는 Anthropic, 직구곰은 Gemini REST라서 하네스가 특정 SDK에 묶이면 안 된다 |
| uv · ruff · mypy(strict) · pytest | 잠금 파일로 재현. 테스트 185개는 모델 호출 없이 결정적으로 돈다 |

## 🚀 실행

```bash
uv sync
uv run pytest -q                                  # 185 passed
LANGGRAPH_STRICT_MSGPACK=true uv run pytest -q    # 엄격 직렬화 모드
uv run python -m examples.cs_reply.demo           # 위 데모
```

새 프로젝트에 붙이는 방법:
1. `HarnessSpec`을 채운다(prepare·generate·validate·fallback, 필요하면 approval·commit).
2. 테스트에 `await assert_spec_contract(spec, inp=..., deps=...)` 한 줄을 넣는다.
3. 평가하려면 `EvalAdapter`와 골든셋을 만들어 `harness eval`로 돌린다.

설계 원본은 [docs/design.md](docs/design.md), 결정 기록은 [docs/decisions.md](docs/decisions.md)에 있다.

## 💡 회고

- **잘된 점:** 공용 계약(`spec.py`)을 먼저 고정한 덕분에 코어·평가·예제 두 개를 병렬로 만들고 충돌 없이 합칠 수 있었다. 통합 후 독립 리뷰에서 나온 Critical 1건(발송 중복)과 Warning 2건을 모두 회귀 테스트로 막았다.
- **남은 것:**
  - 실모델 어댑터(Anthropic·Gemini)를 붙여 시뮬레이션이 아닌 수치를 내야 한다.
  - 첨삭 검증기가 못 보는 말투 실패를 잡을 검증기를 추가해야 한다.
  - postgres 체크포인터는 실제 연결로 검증하지 않았다.
