"""보존 사실 추출 — 결정론 정규식 규칙. 런타임 검증(validate)의 기준이다.

원본(Persona_ize)은 날짜·수량·사람·약속·조건·부정까지 넓게 읽지만, 여기서는 사례를 보여 줄 만큼만
단순화했다: 금액, 날짜, 요일, 시각, 도로명 주소, 숫자+단위, @이름, 따옴표 속 이름.

규칙은 우선순위 순서대로 적용하고, 앞 규칙이 잡은 구간과 겹치는 매치는 버린다
(예: '12월 5일'을 날짜로 잡았으면 '5일'을 수량으로 또 잡지 않는다).
"""

from __future__ import annotations

import re

_UNITS = (
    "개|명|층|호|번|부|장|건|종|박|일간|일|시간|분|주|개월|년|페이지|%|km|kg|g|m"  # 긴 단위 먼저
)

# (이름, 패턴, 사실로 쓸 그룹 번호). 순서가 우선순위다.
_RULES: tuple[tuple[str, re.Pattern[str], int], ...] = (
    ("quoted", re.compile(r'"([^"\n]+)"|“([^”\n]+)”'), -1),
    ("mention", re.compile(r"@[0-9A-Za-z가-힣_]+"), 0),
    ("money", re.compile(r"\d[\d,]*\s*(?:만\s*)?원"), 0),
    ("date", re.compile(r"\d{1,2}\s*월\s*\d{1,2}\s*일|\d{4}-\d{2}-\d{2}"), 0),
    ("weekday", re.compile(r"[월화수목금토일]요일"), 0),
    (
        "time",
        re.compile(
            r"(?:(?:오전|오후|아침|저녁|밤|새벽)\s*)?\d{1,2}\s*시(?!간)(?:\s*\d{1,2}\s*분|\s*반)?"
            r"|\d{1,2}:\d{2}"
        ),
        0,
    ),
    # 번호 뒤에 단위가 붙으면 주소가 아니다 ('출발로 2장')
    ("address", re.compile(rf"[가-힣]+(?:로|길)\s*\d++(?:-\d++)?+(?!\s*(?:{_UNITS}))"), 0),
    ("quantity", re.compile(rf"\d[\d,.]*\s*(?:{_UNITS})"), 0),
    ("number", re.compile(r"(?<![\d-])\d{2,}(?![\d-])"), 0),
)


def extract_facts(text: str) -> list[str]:
    """초안에서 보존 사실을 뽑는다. 등장 순서, 중복 제거."""
    taken: list[tuple[int, int]] = []
    found: list[tuple[int, str]] = []
    for _name, pattern, group in _RULES:
        for m in pattern.finditer(text):
            if group == -1:  # 따옴표: 비어 있지 않은 그룹 하나 (따옴표 자체는 빼고 이름만)
                idx = next(i for i in range(1, (pattern.groups or 0) + 1) if m.group(i))
                start, end = m.span(idx)
            else:
                start, end = m.span(group)
            if any(start < e and s < end for s, e in taken):
                continue
            value = text[start:end].strip()
            if value:
                taken.append((start, end))
                found.append((start, value))
    seen: set[str] = set()
    out: list[str] = []
    for _pos, value in sorted(found):
        if value not in seen:
            seen.add(value)
            out.append(value)
    return out


def normalize(text: str) -> str:
    """비교용 정규화: 자릿수 쉼표를 지우고 공백을 한 칸으로 ('35,000  원' → '35000 원')."""
    text = re.sub(r"(?<=\d),(?=\d)", "", text)
    return re.sub(r"\s+", " ", text).strip()


def contains_fact(text: str, fact: str) -> bool:
    """정규화한 text 안에 fact가 있는가. 띄어쓰기 차이는 무시한다 ('오후3시' == '오후 3시').

    공백을 아예 지우고 비교하면 '한빛로 42 3층'이 '423층'이 되어 숫자 경계가 사라진다. 그래서
    공백은 남긴 채 fact의 글자 사이에 `\\s*`를 허용한다. 숫자로 시작/끝나는 사실은 앞뒤에 다른
    숫자가 붙으면 다른 값으로 본다 ('5000원'이 '15000원' 안에 있다고 통과시키지 않는다).
    """
    nf = normalize(fact).replace(" ", "")
    if not nf:
        return True
    body = r"\s*".join(re.escape(ch) for ch in nf)
    pre = r"(?<!\d)" if nf[0].isdigit() else ""
    post = r"(?!\d)" if nf[-1].isdigit() else ""
    return re.search(pre + body + post, normalize(text)) is not None
