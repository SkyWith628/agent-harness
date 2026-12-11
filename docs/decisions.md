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

## 2026-12-03 하네스 자동 개선 실험(Harness² 경량판) — P0 실모델 baseline
- 맥락: Google Cloud AI Research의 Harness²(arXiv 2610.14224)는 정답 없이 하네스를 Propose→Probe(같은 조건 비교)→Compose로 고친다. 이 레포는 골든셋 라벨(oracle)이라는 정답이 있어 그 약점(검증 없는 판단)이 없다. 첫 적용 대상으로 삼는다.
- 결정: 대상은 rewrite 예제만. 편집 허용 = `build_prompt` 지시문·재시도 힌트 문구·`max_attempts`(1~3). 동결 = oracle(`eval.py`)·골든셋·runner·conditions·fallback·graph·persistence/redact. validate 규칙 추가는 2차로 보류(oracle 엿보기 위험).
- 데이터: 골든셋 60건(dev 30 / holdout 30, 격식 비율 맞춤). 편집기는 dev 실패 사유만 본다. holdout은 마지막에 한 번만.
- 판정: success(ok∧oracle) 상승 + harmful 증가 0이어야 채택. 증거가 애매하면 유지.
- 모델: 실행 = Claude Haiku 5.5(개선 루프) + Opus 5.5(baseline 비교용), 편집기 = Opus 5.5. effort는 명시 `low`. 현재 모델은 temperature를 받지 않아(400) 편차는 `--repeat 3`으로만 흡수. 평가 어댑터에서는 서버 측 refusal fallback을 끈다(다른 모델 결과가 섞이면 비교가 무너진다).
- P0 go/no-go: Haiku `loop_on` dev success ≥ 95%면 개선 여지 없음으로 기록하고 중단.
- 대안: skywith(Claude Code 플러그인)에 먼저 적용 → 과제셋을 세션 기록에서 만들어야 해 정답이 약하다. 정답이 있는 이 레포가 먼저.

## 2026-12-03 P0 결과 — 실모델에서는 검증 루프가 한 번도 돌지 않았다 (no-go 기준 충족)
- 측정: dev 30건 × 3조건 × 3회, effort low. CSV는 `evals/results/baseline-{haiku,opus}-dev.csv`(gitignore).
  - Haiku 5.5 success: loop_off 95.6 / loop_on 95.6 / validator_off 93.3%, harmful 4.4 / 4.4 / 6.7%
  - Opus 5.5 success: loop_off 92.2 / loop_on 93.3 / validator_off 90.0%, harmful 7.8 / 6.7 / 10.0%
  - 재시도 0회 / 540행. 런타임 검증기(사실 보존)가 한 번도 실패하지 않았다. 시뮬레이션의 사실 누락률(20%)은 실모델과 맞지 않았다.
- 실패는 4케이스에 몰린다: 해요체로 바꾸면서 `ㅎㅎ`를 남김(rw04·rw33·rw53, 가족 대상) / `2~3일` 표기 변형(rw24, 검증기는 정규화해 통과, oracle은 글자 그대로라 실패). 전부 검증기가 보지 않는 영역(말투·표기)이다.
- Opus가 Haiku보다 낮은 건 가족에게 `ㅎㅎ`를 남기는 쪽을 택해서다. 모델 오류보다 라벨 정책(해요체면 이모티콘 금지)과의 불일치에 가깝다.
- 판정: Haiku loop_on success 95.6% ≥ 95% → 설정한 기준상 no-go. 남은 여지(약 1~2케이스)는 반복 편차와 구분하기 어렵다.
- 토큰: Haiku 80K, Opus 76K (호출당 약 280토큰).

## 2026-12-03 어려운 골든셋(rewrite_hard) 추가
- 맥락: P0에서 Haiku가 기존 60건을 95.6% 풀어 개선 여지가 없었다(재시도 0회). 하네스 개선 효과를 보려면 실모델이 실제로 틀리는 입력이 필요하다.
- 결정: 40건(dev 20 / holdout 20)을 5유형 × 8건으로 새로 만든다. 기존 60건은 그대로 둔다(쉬운 세트 = 회귀 확인용).
  1) 사실 6개 이상 긴 초안 2) 헷갈리는 비슷한 숫자(12월 3일·12월 13일) 3) 격식 낮추기(합쇼체 초안 → 반말·해요체) 4) 줄임말·이모티콘 많은 초안 → 격식체 5) 뜻을 바꾸는 조건·부정어(불가·제외·선착순)
- 유형 5의 must_keep은 사실 추출기가 못 잡는다 → 런타임 검증기 사각지대. 루프가 아니라 프롬프트 편집만 고칠 수 있는 실패로 일부러 넣는다.
- 라벨 원칙: P0의 `ㅎㅎ`(가족 대상)·`2~3일` 같은 논쟁적 정책·표기 라벨은 피한다. must_keep은 글자 그대로 남아야 맞는 값(숫자·이름·조건어)만.

## 2026-12-03 어려운 세트 baseline — go, 실패는 조건어(condition)에 몰린다
- 측정: rewrite_hard_dev 20건 × 3조건 × 3회. CSV `evals/results/hard-{haiku,opus}-dev.csv`. 토큰 Haiku 68K, Opus 67K.
  - Haiku success: loop_off 81.7 / loop_on 83.3 / validator_off 78.3%, harmful 11.7 / 16.7 / 21.7%, loop_off fallback 6.7%
  - Opus success: loop_off 86.7 / loop_on 85.0 / validator_off 90.0%, harmful 13.3 / 15.0 / 10.0%
- 판정: Haiku loop_on 83.3% < 95% → go.
- 재시도가 처음으로 돌았다: Haiku hd11에서 3회, 전부 회복(loop_off에서는 fallback). 원인은 "아침 8시"를 "오전 8시"로 바꾼 것 — 검증기가 잡고 힌트로 고쳤다. 뜻은 같아서 루프 효과라기보다 표기 보존 효과다.
- loop_on 유형별 success — Haiku: long 12/12, similar 12/12, slang 12/12, down 11/12, condition 3/12. Opus: condition 6/12, similar 9/12(hd15 `ㅠ` 유지), 나머지 만점.
- 실패 대부분이 케이스별로 3회 중 3회(편차가 아니라 안정적 실패). condition 실패(hd33·hd35·hd37의 "불가"·"못 가"·"안 보내")는 검증기가 보지 않는 영역이라 루프로는 못 고친다 → 프롬프트 편집 대상.
- 주의: condition 실패가 진짜 뜻 손실인지, 같은 뜻을 다른 말로 쓴 라벨 문제인지는 CSV에 출력 본문이 없어 확인하지 못했다. P1 전에 출력 본문을 확인한다.

## 2026-12-03 condition 실패 출력 확인 — 대부분 라벨 문제, 일부는 단정 약화
- 확인: Haiku로 hd33·hd35·hd37을 3회씩 생성(9회). 9건 모두 조건의 뜻 자체는 남았다.
  - hd37: "중복 사용 불가" → "함께 사용하실 수 없어요" — 같은 뜻, 순수 라벨 문제.
  - hd35: "못 가" → "못 갈 것 같아요", "안 보내" → "보내지 않으셔도" — 뜻은 같고, "것 같아요"로 단정이 조금 약해짐.
  - hd33: "환불 불가" → "환불이 어렵습니다"(2/3) — 구속력 있는 안내를 완곡하게 바꿈. 고객 분쟁 소지가 있어 실제 결함으로 볼 만하다.
- 결론: 글자 그대로 비교하는 oracle은 조건어 유형을 재기에 맞지 않다. 이대로 P1을 하면 "단어를 그대로 써라"로 채점기에 맞추는 실험이 된다.
- 결정 대기: condition 라벨을 바꿀지(동의어 허용 + 단정 약화 표현 금지 등). 바꾸면 oracle 코드가 바뀌므로 baseline을 다시 잰다.

## 2026-12-03 condition 라벨 — 동의어 허용 + 고객·업무 대상 완곡 금지 (A안)
- 결정: must_keep 항목을 문자열 또는 **문자열 목록(하나라도 있으면 통과)**으로 받는다. 동의어는 "환불되지 않", "함께 사용"처럼 대상 명사에 붙인 구 단위로만 적는다(맨 "않"·"없"은 다른 문장에 걸려 거짓 통과가 난다).
- 완곡 금지: 고객·팀원·고객사 대상(hd33·34·36·37·40)은 must_not_contain에 "어렵"·"어려우"·"것 같"을 넣는다. 가족(hd35)·교수님(hd38, 초안이 이미 "어려워")은 넣지 않는다 — 수신자별 라벨이라 oracle 코드는 대상을 모른다.
- 첫 대안은 초안에 있는 원래 단어로 둔다(테스트가 확인). 대체 결과(fallback) 판정은 그대로.
- 리스크: holdout 출력은 본 적이 없어 동의어 목록이 모자랄 수 있다. 라벨은 dev 출력에 맞춘 게 아니라 뜻 기준으로 적었고, holdout은 P3에서 한 번만 연다.
- 영향: oracle이 바뀌었으므로 hard dev baseline(Haiku·Opus)을 다시 잰다. 기존 hard-*-dev.csv는 비교용으로 남긴다.

## 2026-12-06 hard dev baseline 재측정 (A안 라벨) — 여전히 go
- 측정: rewrite_hard_dev 20건 × 3조건 × 3회. CSV `evals/results/hard2-{haiku,opus}-dev.csv` (옛 라벨 결과 hard-*.csv는 비교용으로 남김). 토큰 Haiku 70K, Opus 69K.
  - Haiku success: loop_off 90.0 / loop_on 85.0 / validator_off 85.0%, harmful 5.0 / 10.0 / 15.0% (옛 라벨 loop_on 83.3%)
  - Opus success: loop_off 90.0 / loop_on 95.0 / validator_off 95.0%, harmful 6.7 / 5.0 / 5.0% (옛 라벨 loop_on 85.0%)
- loop_on condition: Haiku 7/12(옛 3/12), Opus 10/12(옛 6/12). Haiku similar 9/12는 hd11이 재시도 뒤 fallback으로 끝난 3회 — 지난번(재시도로 회복)과 다른 반복 편차.
- 판정: Haiku loop_on 85.0% < 95% → go. 남은 Haiku 실패의 중심은 hd33.
- 출력 확인(Haiku 6회, hd33·hd37 각 3회):
  - hd33: 3회 중 2회 "환불이 어려움/어려우니" → 완곡 금지가 의도대로 잡은 진짜 결함. 사유가 `missing:환불 불가`로 찍히는 건 oracle이 누락을 금지어보다 먼저 보기 때문.
  - hd33 1회는 "취소가 되지 않으며, 환불이 불가" — 원문에 없는 "취소 불가"를 덧붙였는데 통과. 사실 추가는 oracle 사각지대.
  - hd37: "중복으로 사용하실 수는 없어요" — 조사 "는"이 끼어 동의어 "사용하실 수 없"에 안 걸림. 라벨 누락(뜻은 보존).

## 2026-12-10 condition 동의어에 조사 "는" 변형 추가
- 근거: hd37 출력 "사용하실 수는 없어요"가 "사용하실 수 없"에 안 걸렸다(뜻 보존, 라벨 누락).
- 결정: condition 케이스의 "…수 없"·"…지 않" 동의어마다 "…수는 없"·"…지는 않"을 기계적으로 붙인다. 특정 출력 문장을 라벨에 넣은 게 아니라 같은 규칙을 모든 condition 케이스에 적용한다.
- 영향: 채점이 바뀌었으므로 dev baseline을 다시 잰다(hard3-*.csv). 이 측정을 P1 비교 기준으로 쓴다.

## 2026-12-10 P1 수동 1라운드(프롬프트 편집) — 어려운 세트는 오르고 기본 세트는 내려감, 합계 변화 없음
- 비교 기준: 조사 보완 라벨로 다시 잰 hard dev(`hard3-*.csv`). Haiku loop_on 86.7%(실패 hd11·hd21·hd33·hd35), Opus 95.0%.
- 편집(`build_prompt`만, dev 실패 사유 기준, 예시는 dev 케이스에서 가져오지 않음): ① 시각 표기 유지 ② 조건·금지·거절은 단정, 완곡·조건 추가 금지 ③ 반말·해요체 전환 시 "~습니다/~입니다" 어미 금지.
- 결과(Haiku, `p1-haiku-{hard,base}-dev.csv`):
  - hard dev loop_on 86.7 → 95.0%. hd21·hd33·hd35는 고쳐졌고 hd11도 9회 중 2회만 실패.
  - 새 실패: hd15 9회 중 7회 `ㅠ`를 남김(편집 전 0회).
  - 기본 dev loop_on 95.6(P0) → 90.0%. rw24(`2~3일`)는 고쳐졌지만 rw04·rw33이 새로 `ㅎㅎ`를 남김(9/9). rw53은 계속 실패.
  - 합계(hard 60 + base 90): 편집 전 138/150, 편집 뒤 138/150 → 순개선 0.
- 해석: "그대로 둬라"를 세게 걸자 이모티콘(ㅎㅎ·ㅠ)까지 보존하는 부작용이 났다. 어려운 세트만 봤으면 +8.3%p로 보였을 것 — 기본 세트를 회귀 검사로 같이 돌려야 하는 이유.
- 다음 후보: 2라운드에서 "이모티콘·자음 표현은 목표 말투에 맞게 뺀다"를 넣는다. 단 `ㅎㅎ`(가족 대상) 라벨은 P0부터 논쟁적이었으므로 이 규칙이 라벨 정책을 따라가는 편집인지 먼저 정한다.

## 2026-12-10 P1 2라운드 — 이모티콘·반말 어미 규칙 추가, 두 세트 모두 개선
- 편집(`build_prompt`): ④ 해요체·합쇼체 전환 시 반말 어미(~어/~야/~게) 금지 ⑤ 해요체·합쇼체에서 자음 이모티콘(ㅋㅋ·ㅎㅎ·ㅠ) 제거, 필요하면 말로 풀기. 이모티콘 금지 라벨이 걸린 케이스는 모두 해요체 목표라 말투 기준 규칙과 라벨이 일치한다.
- 결과(Haiku loop_on success, `p1r2-haiku-{hard,base}-dev.csv`):
  - hard dev 86.7(편집 전) → 95.0(1R) → **98.3%**. 남은 실패는 hd11 fallback 1회(`아침 8시`).
  - 기본 dev 95.6(P0) → 90.0(1R) → **98.9%**. 남은 실패는 rw53 `살게` 1회.
  - 합계 150건: 138 → 138 → **148**. harmful: hard 10.0 → 0.0%, 기본 10.0 → 1.1%.
- 비용: 지시문이 길어져 호출 토큰이 늘었다 — hard loop_on 23.4K → 41.9K(+79%), 기본 47.0K → 55.3K(+18%).
- 주의 ① 규칙을 dev 실패를 보고 썼으므로 dev 점수는 낙관적이다. 일반화는 holdout(P3)에서만 확인한다.
- 주의 ② 개선은 거의 전부 프롬프트에서 왔다. loop_off·loop_on 차이가 1~2%p라 "검증 루프 효과"라고 부를 근거는 약하다.

## 2026-12-10 P3 holdout 1회 — 편집 전·후 프롬프트 비교 (Haiku)
- 방법: 편집 전 지시문(HEAD의 spec.py)과 2라운드 지시문으로 holdout 두 세트를 같은 날 각각 3조건 × 3회. CSV `evals/results/p3-{v0,v2}-{hard,base}-holdout.csv`. holdout은 이것으로 소진 — 이후 편집 근거로 쓰지 않는다.
- loop_on success: hard holdout 80.0 → **91.7%**(+11.7%p), 기본 holdout 96.7 → **100.0%**. 합계 150건 135 → 145. harmful: hard 20.0 → 8.3%, 기본 3.3 → 0.0%.
- dev와 비교: hard dev 98.3% vs holdout 91.7% — dev 점수가 약 6.6%p 낙관적이었다. 개선 방향은 holdout에서도 유지됐다.
- 편집으로 고쳐진 holdout 실패: hd38 `불참`(8→0), hd40 `수동`(8→0), hd34(1→0), 기본 rw21 `3번 승강장`(5→0).
- 남은 실패: hd28 `🙏` 9/9(규칙이 "자음 이모티콘"만 말해 그림 이모지는 못 덮음), hd36 세 조건 9회 중 5회 실패(`금지` 4·`팀장 승인` 1, loop_on은 0회. 출력 미확인 — 라벨 동의어 부족인지 실제 누락인지 모름), hd20·hd30 각 1회.
- 루프 효과: holdout 재시도 0회, loop_off 대비 loop_on 차이 hard -3.3(편집 전)·+1.7%p(편집 후), 기본 -1.1·0%p → 이 세트에서 검증 루프의 기여는 측정 편차 수준. 개선의 원천은 프롬프트다.
- 비용: 지시문이 길어져 호출 토큰이 약 2배(hard 22.9K → 44.6K, 기본 27.1K → 54.9K).
