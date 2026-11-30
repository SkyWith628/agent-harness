# agent-harness 설계

> 생성 → 검증 → 재시도 → (사람 승인) → 완료/안전한 대체 결과를 공통 뼈대로 두고, 프로젝트마다 검증기와 안전장치만 갈아 끼운다.

출발점: persona-ize `backend/app/ai/workflow.py` (상태만 보는 갈림길, 재생성 1회 상한, 체크포인터·추적 차단).
결정의 근거는 [decisions.md](decisions.md).

## 1. 범위
- 한다: 고정 워크플로 뼈대, 바꿔 끼우는 자리(`HarnessSpec`), 적합성 테스트, 평가 러너, 사례 2개
- 안 한다: 모델이 라우팅하는 자율 루프, 멀티 에이전트, LangGraph Platform, UI

## 2. 그래프

```
START → prepare → generate ─┬→ validate ─┬→ [approve] ─┬→ finalize → END
                            │            │             ├→ validate (Edit)
                            │            │             └→ fallback → END
                            ├→ generate (거절 + 기회 남음)
                            └→ fallback (장애 / 기회 없음)
                 validate 실패 + 기회 남음 → generate / 기회 없음 → fallback
```

갈림길 3개, 모두 상태만 보는 순수 함수:
- `after_generate`: output → validate / refusal + 기회 → generate / unavailable 또는 기회 없음 → fallback
- `after_validate`: 통과 → approve(있으면) 또는 finalize / 실패 + 기회 → generate / 아니면 fallback
- `after_approve`: Approve → finalize / Edit → validate / Reject → fallback

## 3. 바꿔 끼우는 자리

```python
@dataclass(frozen=True)
class HarnessSpec(Generic[I, C, O]):
    prepare: Callable[[I, Deps], Awaitable[C]]
    generate: Callable[[C, list[AttemptRecord], Deps], Awaitable[GenOutcome[O]]]
    validate: Callable[[C, O, Deps], Awaitable[Report]]
    fallback: Callable[[C, list[AttemptRecord]], O]
    commit: Callable[[O, str, Deps], Awaitable[None]] | None = None  # 부수효과 유일 지점
    approval: ApprovalPolicy[O] | None = None
    persistence: Literal["none", "memory", "sqlite", "postgres"] = "none"
    tracing: Literal["off", "on"] = "off"
    max_attempts: int = 2
    max_edits: int = 2
    redact: Callable[[O], object] | None = None
    serde_types: tuple[type, ...] = ()  # 체크포인트 직렬화 허용 목록


h = Harness(spec)  # 잘못된 조합은 ConfigError
result = await h.run(inp, deps=deps, thread_id=...)  # HarnessResult | Pending. 쓴 thread_id는 거부
await h.resume(tid, Approve() | Reject(r) | Edit(o), deps=deps)
await h.expire(tid, deps=deps)  # fail_reason="timeout"
await h.retry_commit(tid, deps=deps)  # commit 예외로 멈춘 스레드, 같은 멱등 키
```

| 자리 | Persona_ize (첨삭) | 직구곰 (CS 응대) |
|---|---|---|
| prepare | 의도·보존 항목·검색 | 문의 분류·주문/배송 조회 |
| generate | 첨삭 생성 | 답변 초안 생성 |
| validate | 사실 보존 검사 | 주문 사실 일치, 환불·보상 약속 금지 |
| fallback | 원문 유지 | 사람 인계 안내 문구 |
| approval | 없음 | 민감 문의(환불·클레임)만 |
| commit | 없음 | 답변 발송 (멱등) |
| persistence | none (개인정보) | sqlite (승인 대기 후 재개) |
| tracing | off | on |

## 4. 설계 원칙
1. **의존성은 state 밖.** state에는 직렬화되는 데이터만, 모델 클라이언트·검색기·DB는 `context_schema` + `Runtime[Deps]`. (persona-ize는 retriever를 state에 넣는데, 체크포인터를 켜면 깨진다.)
2. **잘못된 조합은 build 시 거부.** approval이 있는데 persistence="none" → `ConfigError` (interrupt는 checkpointer + thread_id가 있어야 재개된다).
3. **부수효과는 finalize 한 곳, 멱등 키.** approve 노드는 interrupt만 부른다(재개 시 처음부터 다시 실행되므로). `commit` 키는 `{thread_id}:{attempt}`.
4. **fail-closed.**

   | 상황 | 처리 |
   |---|---|
   | 모델 장애 `ModelUnavailable` | 재시도 없이 fallback |
   | 모델 거절 | 기회 남으면 재생성 |
   | 검증기 예외 | 실패 간주, `fail_reason="validator_error"` → fallback |
   | fallback 예외 | 허용 안 함 (적합성 테스트로 차단) |

5. **상한 두 개.** 재생성 `max_attempts`, 사람 수정 `max_edits`(Edit은 시도를 쓰지 않지만 다시 validate한다). `recursion_limit = 2 + 2·max_attempts + 2·(max_edits+1) + 여유분`.
6. **승인 응답 3종.** `Approve() | Reject(reason) | Edit(output)`. 방치된 스레드는 `expire(thread_id)`가 `Reject("timeout")`으로 재개. interrupt payload는 체크포인트에 남으므로 `approval_view(output)`로 최소화.
7. **추적 꺼도 로컬 기록.** 결과에 `trace: list[AttemptRecord]`(시도·outcome·실패 사유·지연). `tracing="off"`면 실행 구간을 `langsmith.tracing_context(enabled=False)`로 감싼다. 개인정보 모드는 `redact`로 본문 제외.

## 5. 평가
- `harness eval --spec pkg:SPEC --golden cases.jsonl --conditions loop_off,loop_on,validator_off --repeat 3`
- 조건 = spec 덮어쓰기: `loop_off={max_attempts: 1}`, `validator_off={validate: always_pass}`
- 채점 = 케이스별 독립 `oracle` (런타임 검증기와 분리)
- 승인 있는 spec은 `EvalAdapter.auto_decide`로 대체, 저장은 memory로 강제(승인 없으면 none)
- CSV 열: `case_id, condition, run, attempts, edits, status, oracle_pass, oracle_reason, fell_back, fail_reason, approved, committed, latency_ms, tokens`
- 요약 지표: oracle(안전 fallback 포함), **success**(ok ∧ oracle), **harmful**(ok ∧ ¬oracle), fallback, 평균 시도, p50/p95, 토큰
- seed = sha256(case_id, run) — 같은 케이스·반복이면 조건이 달라도 같은 시뮬레이션
- 결과는 합성 데이터임을 밝히고 조건 간 비교로만 제시

## 6. 테스트
- 갈림길 순수 함수 단위 테스트
- 가짜 모델로 경로별 그래프 테스트: 통과 / 재시도 후 통과 / 거절 반복 / 장애
- `InMemorySaver`로 interrupt → resume (Approve·Edit·Reject·expire), commit 1회 호출 확인
- `ConfigError` 조합 테스트, recursion_limit 최악 경로
- `harness.testing.assert_spec_contract(spec)` — 다른 프로젝트가 자기 spec 검사: 전 경로 통과, state 직렬화 왕복, fallback 무예외, 설정 조합

모두 모델 호출 없음 → CI에서 결정적.

## 7. 구조 (예정)
```
src/harness/   spec.py · graph.py · routes.py · run.py · approval.py · testing.py · eval/
examples/      rewrite/ (Persona_ize 단순화) · cs_reply/ (직구곰 CS)
tests/
evals/         golden/*.jsonl · results/ (git 제외)
```

## 8. 마일스톤
1. **M1** 코어: pyproject, `HarnessSpec`, `build_graph`, 갈림길, `run` + 테스트 + verify.json
2. **M2** `examples/rewrite` + 평가 러너 + loop 유무 비교
3. **M3** `examples/cs_reply`: 승인·sqlite 체크포인터·재개·멱등 commit
4. **M4** "같은 뼈대, 다른 안전장치" 비교 표 + README(portfolio)

## 9. 확인할 것
- `langgraph-checkpoint-sqlite` / `-postgres` 패키지명·버전 호환 (M1에서 PyPI 확인)
- `interrupt`의 resume 응답 스키마 검증 방식(1.2에서 `response_schema` 지원 여부)
