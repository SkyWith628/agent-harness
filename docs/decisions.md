# 결정 로그

형식: `## YYYY-MM-DD 제목` → 맥락 / 결정 / 대안 / 결과

## 2026-11-30 별도 레포로 시작
- 맥락: 출발점은 persona-ize의 `backend/app/ai/workflow.py`. persona-ize는 공모전(2026-12) 진행 중.
- 결정: `agent-harness` 별도 레포. 원본 레포를 import하지 않고 예제는 합성 데이터로 옮긴다.
- 대안: persona-ize 안 패키지 → 공모전 코드에 위험, 재사용 주장도 약해짐.

## 2026-11-30 직구곰 사례는 발주가 아니라 CS 응대
- 맥락: 처음 후보안은 "검증기=마진·가격 가드, 발주 전 승인". 그런데 직구곰은 "돈 구간(소싱·컴플·마진·발주)은 결정론 코드, 판단(평가·콘텐츠·CS)만 LLM"이 핵심 설계다.
- 결정: 하네스를 LLM 구간인 CS 응대에 적용한다. 검증기=주문 사실 일치·환불/보상 약속 금지, 승인=민감 문의, fallback=사람 인계 문구, commit=답변 발송(멱등).
- 대안: 발주에 적용 → 직구곰의 "LLM을 금전 판단에서 배제" 원칙과 충돌.

## 2026-11-30 승인 + 저장 없음 조합은 build 시 거부
- 맥락: LangGraph `interrupt()`/`Command(resume=...)`는 checkpointer와 thread_id가 있어야 재개된다(공식 문서 확인).
- 결정: `build_graph`가 `ConfigError`로 거부한다.

## 2026-11-30 부수효과는 finalize 한 곳, 멱등 키
- 맥락: 재개 시 interrupt를 부른 노드가 처음부터 다시 실행된다(LangGraph 테스트 `call_count == 2`). 부수효과 후 체크포인트 저장 전에 죽어도 다시 돈다.
- 결정: approve 노드는 interrupt만. 실제 행동은 `commit(result, idempotency_key)`에서만, 키는 `{thread_id}:{attempt}`.

## 2026-11-30 평가 판정기는 런타임 검증기와 분리
- 맥락: 같은 검증기로 채점하면 "검증 루프가 실패를 줄였다"가 순환 논리.
- 결정: 골든셋 케이스마다 독립 `oracle`. 결과는 합성 데이터임을 밝히고 조건 간 비교로만 제시.

## 2026-11-30 사람 수정(Edit) 처리
- 결정: Edit은 다시 validate한다. 통과하면 수정 자체를 승인으로 보고 바로 finalize(`approved=True`). 실패하면 수정 기회가 남았을 때 다시 approve로, 없으면 fallback `edit_limit`. 검증 실패한 수정본을 Approve해도 fallback `validation_failed`(fail-closed).
- 대안: 통과한 수정본을 한 번 더 승인받기 → 같은 사람에게 두 번 묻는 셈이라 뺐다.

## 2026-11-30 거절·fallback 결과는 commit하지 않는다
- 결정: commit은 finalize에서만. Reject·검증 실패·장애로 fallback되면 인계 문구를 결과로 돌려주되 `committed=False`. 인계 건은 담당자 큐로 간다(직구곰 원본의 ESCALATE도 응답 보류).
- `expire()`의 fail_reason은 `timeout`(`rejected:timeout` 아님).

## 2026-11-30 체크포인트를 거치면 tuple이 list가 된다
- 맥락: LangGraph 기본 직렬화기는 tuple을 list로 복원한다.
- 결정: 하네스는 결과를 만들 때 `reasons`를 tuple로 되돌린다. spec의 ctx·output에는 tuple 대신 list를 쓴다 — `assert_spec_contract`가 왕복 불일치를 잡는다.

## 2026-11-30 평가 지표에 success·harmful 추가
- 맥락: oracle은 안전한 fallback도 통과로 센다. 그래서 첨삭 loop_off(fallback 48%)의 oracle 통과율이 loop_on보다 높게 나와 루프 효과를 가렸다.
- 결정: `success` = status ok ∧ oracle 통과(쓸 수 있는 결과), `harmful` = status ok ∧ oracle 실패(잘못된 결과가 밖으로 나감)를 함께 본다.
- 첫 결과(합성, 90행/조건): 첨삭 success 51.1→76.7%, harmful 1.1→4.4% (loop_off→loop_on), validator_off harmful 46.7%. CS success 37.8→64.4%, harmful 0→0%, validator_off harmful 24.4%.
- 해석: 첨삭 loop_on의 harmful 증가는 검증기가 사실만 보고 말투는 못 보기 때문 — 재시도로 내보낸 출력이 늘수록 oracle만 잡는 말투 실패가 늘어난다. 검증기가 못 보는 실패 유형이 숫자로 드러난 것.

## 2026-11-30 commit 실패는 retry_commit으로 이어 간다
- 맥락: commit이 예외를 던지면 스레드가 finalize에 멈추고, resume/expire는 승인 대기가 아니라며 거부해 복구할 길이 없었다(리뷰 Warning).
- 결정: `Harness.retry_commit(thread_id)` — finalize에 멈춘 스레드만 다시 돌린다. 키는 처음과 같은 `{thread_id}:{attempts}`. 저장 없는 spec은 상태가 없어 ConfigError, 예외는 run/resume 호출자에게 그대로 간다.
- 계약: commit은 키로 중복 제거해야 한다(재시도·동시 resume에서 같은 키로 다시 불릴 수 있다). spec.py 주석에 명시.

## 2026-11-30 체크포인트 직렬화는 허용 목록으로
- 맥락: `LANGGRAPH_STRICT_MSGPACK=true`면 등록 안 된 dataclass가 dict로 복원돼 재개가 깨졌다(테스트 16건). 기본 모드도 "향후 차단" 경고.
- 결정: `HarnessSpec.serde_types`에 사용자 타입을 등록한다. 내부 InMemorySaver는 하네스 타입 + serde_types만 복원하는 직렬화기로 만들고, 넘겨받은 checkpointer에는 `with_allowlist`로 더한다. `assert_spec_contract`도 같은 직렬화기로 inp·ctx·output을 왕복해 빠진 타입을 잡는다.
- 한계: 넘겨받은 checkpointer(sqlite 등)가 기본(허용) 모드면 allowlist가 적용되지 않아 경고는 남는다 — 엄격 모드에서만 강제된다.
- 예제의 "dict도 받는" 우회 분기는 문제를 숨겨서 지우고 TypeError로 바꿨다.
