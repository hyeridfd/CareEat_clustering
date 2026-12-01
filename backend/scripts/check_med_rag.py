# -*- coding: utf-8 -*-
"""약물 에이전트 근거(RAG) 점검 — 조사표 약 종류별로 실제 Supabase 검색 결과를 본다

    python scripts/check_med_rag.py                     # 기본 사례 4개
    python scripts/check_med_rag.py 당뇨병약 고혈압약     # 약 종류를 직접 지정 (사례 1개)

  보는 것
    · 고정 연결(linked): 조사표 약 종류마다 'HEALTHKR_FI · 약효군 요약 · <종류>' 가 붙는가
    · 검색 근거(search): HEALTHKR_FI·DRUG_FOOD 조항이 조사표 약 종류 것만 나오는가 (다른 종류가 섞이면 [!!])
    · backend 가 supabase 인가 (local 로 떨어졌으면 error 를 보여 준다)
  ※ 식별정보 없음 — 가짜 Assessment(약 종류만)로 evidence_for 를 부른다. 임베딩 호출: 사례당 질의 3~5개.
"""
from __future__ import annotations

import sys
import types
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND))

from dotenv import load_dotenv                                  # noqa: E402
load_dotenv(BACKEND / ".env")

from diet.agents import rag                                     # noqa: E402

OK, NG = "  [OK]", "  [!!]"
CASES = [["당뇨병약"], ["고혈압약", "항혈전제"], ["치매약", "항우울제"], ["기타"]]


def run(cats: list[str]) -> bool:
    print(f"\n■ 조사표 약 종류: {cats}")
    a = types.SimpleNamespace(agent="medication", active=True, issues=[], constraints=[],
                              outputs={"categories": cats})
    ev = rag.evidence_for(a)
    print(f"    backend = {ev['backend']}" + (f"   error = {ev['error']}" if ev.get("error") else ""))
    print(f"    질의: {ev['queries']}")
    allowed = [c for c in cats if c in rag.HEALTHKR_CATEGORIES]
    want = [f"HEALTHKR_FI · 약효군 요약 · {c}" for c in allowed]
    good = True
    miss = [w for w in want if w not in ev["linked"]]
    print((NG if miss else OK) + f" 고정 연결 {len(want) - len(miss)}/{len(want)}" + (f"  누락: {miss}" if miss else ""))
    good &= not miss
    for sn, ref in zip(ev["snippets"], ev["refs"]):
        src = sn.get("출처", "")
        # 의미 검색으로 붙은 약물 조항이 이 어르신 약 종류에 해당하는가 (고정 연결은 문제·종류로 정해진 것이라 검사하지 않음)
        foreign = ref.get("kind") == "search" and not rag._category_allowed(ref["source_id"], ref.get("section") or "", cats)
        good &= not foreign
        print(f"    {sn['id']} [{ref.get('kind')}]{' [!!] 다른 약 종류' if foreign else ''}  {src[:90]}")
    if ev["backend"] != "supabase":
        print(f"{NG} supabase 가 아니라 {ev['backend']} 로 검색했습니다 (.env 의 SUPABASE 설정·네트워크 확인)")
        good = False
    return good


def main():
    cases = [sys.argv[1:]] if len(sys.argv) > 1 else CASES
    results = [run(c) for c in cases]
    print("\n" + ("모두 정상입니다." if all(results) else f"확인 필요: {sum(not r for r in results)}개 사례"))


if __name__ == "__main__":
    main()
