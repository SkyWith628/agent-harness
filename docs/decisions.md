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
