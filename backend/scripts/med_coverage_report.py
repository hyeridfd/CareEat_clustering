# -*- coding: utf-8 -*-
"""실제 어르신 복약 기록이 약물 에이전트 지식(규칙·식약처 e약은요)에 얼마나 연결되는지 — 집계만 (식별정보 없음)

    python scripts/med_coverage_report.py                    # 전체 시설
    python scripts/med_coverage_report.py --home 헤리티지     # 시설 하나 (nursing_home_id)

  읽는 곳 (Supabase)
    basic_survey.medications        기초조사표 '복용 약물' — 보통 종류 (고혈압약·당뇨약 …)
    resident_medications (is_active) 어르신 기록 탭의 약 이름 (제품명/성분명)
    resident_allergies               알레르기 (참고 집계만)

  보는 것
    1) 복약 정보가 어떤 형태로 있는가 — 종류만 / 약 이름 있음 / 둘 다 / 없음
    2) 약 이름이 지식에 연결되는가 — drug_food_rules 규칙(이름) · 식약처 e약은요 제품 · 둘 다 아님(미매칭)
    3) 약물 에이전트 결과 — 확정 제외(avoid·limit) / '약 이름 확인 필요'(check) / 식약처 제품 조항 / 아무 것도 안 걸림
    4) 미매칭 약 이름 목록 — 규칙·별칭을 보완할 후보

  출력: 화면 + scripts/reports/med_coverage_<시설>_<날짜>.xlsx
        (어르신 ID·이름은 넣지 않는다. 약 이름·종류별 '인원 수'만)
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND))

from dotenv import load_dotenv                                  # noqa: E402
load_dotenv(BACKEND / ".env")

import pandas as pd                                             # noqa: E402

from dependencies import get_supabase                           # noqa: E402
from diet.agents.medication import MedicationAgent, kb, mfds_match, norm  # noqa: E402
from json_fields import decode                                   # noqa: E402


def fetch(sb, table, cols, home=None, active=False):
    rows, start, step = [], 0, 1000
    while True:
        q = sb.table(table).select(cols)
        if home:
            q = q.eq("nursing_home_id", home)
        if active:
            q = q.eq("is_active", True)
        got = q.range(start, start + step - 1).execute().data or []
        rows += got
        if len(got) < step:
            return rows
        start += step


def as_list(x):
    x = decode(x)                     # 글자 단위로 깨진 설문 값 복구 (json_fields)
    if isinstance(x, list):
        return x
    if isinstance(x, str) and x.strip():
        try:
            v = json.loads(x)
            return v if isinstance(v, list) else [v]
        except json.JSONDecodeError:
            return [s.strip() for s in x.split(",") if s.strip()]
    return []


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--home", help="nursing_home_id (없으면 전체)")
    a = ap.parse_args()
    sb = get_supabase()

    residents = fetch(sb, "elderly_residents", "id,nursing_home_id", a.home)
    ids = {r["id"] for r in residents}
    survey = {r["elderly_id"]: r for r in fetch(sb, "basic_survey", "elderly_id,medications") if r["elderly_id"] in ids}
    meds = defaultdict(list)
    for m in fetch(sb, "resident_medications", "elderly_id,name,is_active,food_caution", a.home, active=True):
        meds[m["elderly_id"]].append(m)
    allergies = defaultdict(list)
    for m in fetch(sb, "resident_allergies", "elderly_id,allergen,severity", a.home):
        allergies[m["elderly_id"]].append(m)

    rules = kb()["rules"]
    agent = MedicationAgent()
    form = Counter()
    outcome = Counter()
    name_rows = defaultdict(lambda: {"인원": set(), "규칙": set(), "식약처제품": None, "음식관련": False})
    cat_rows = defaultdict(lambda: {"인원": 0, "규칙(종류)": set()})
    fired = Counter()

    for rid in ids:
        raw = as_list((survey.get(rid) or {}).get("medications"))
        cats = [str(c) for c in raw if c and "복용하지 않음" not in str(c) and str(c) not in ("없음", "기타")]
        recs = meds.get(rid, [])
        if cats or recs:
            form[("종류+약이름" if cats and recs else "약이름만" if recs else "종류만")] += 1
        elif rid not in survey:
            form["복약정보 없음 · 조사표 없음"] += 1
        elif any("복용하지 않음" in str(c) for c in raw):
            form["복약정보 없음 · '복용하지 않음' 응답"] += 1
        elif any(str(c) == "기타" for c in raw):
            form["복약정보 없음 · '기타'만 (내용 미기재)"] += 1
        else:
            form["복약정보 없음 · 문항 미응답"] += 1

        for c in cats:
            cat_rows[c]["인원"] += 1
            cat_rows[c]["규칙(종류)"] |= {r["id"] for r in rules if any(k in c for k in r["match_categories"])}
        for m in recs:
            nm = (m.get("name") or "").strip()
            key = norm(nm) or nm
            row = name_rows[key]
            row["인원"].add(rid)
            row.setdefault("예시", nm)
            row["규칙"] |= {r["id"] for r in rules if any(k.lower() in nm.lower() for k in r["match_names"])}
            if row["식약처제품"] is None:
                prods = mfds_match(nm)
                row["식약처제품"] = prods[0]["name"] if prods else ""
                row["음식관련"] = bool(prods and any(p.get("food") or p.get("timing") for p in prods))

        if not (cats or recs or allergies.get(rid)):
            continue
        res = agent.assess({"medications": cats, "med_records": recs, "allergy_records": allergies.get(rid, [])})
        acts = Counter(i.action for i in res.issues)
        for r in res.outputs.get("fired_rules", []):
            fired[r] += 1
        if cats or recs:
            if any(i.code.startswith("mfds:") for i in res.issues):
                outcome["식약처 제품 조항 연결"] += 1
            if acts.get("avoid") or acts.get("limit"):
                outcome["식재료 제외·제한 (자몽 예방 포함)"] += 1
            if acts.get("check"):
                outcome["'약 이름 확인 필요' (check)"] += 1
            if not [i for i in res.issues if i.code != "allergy"]:
                outcome["복약 정보는 있으나 아무 규칙도 안 걸림"] += 1

    n = len(ids)
    print(f"\n시설: {a.home or '전체'} · 어르신 {n}명\n")
    print("1) 복약 정보 형태")
    if not n:
        print("   [!!] 어르신이 없습니다 — --home 값(nursing_home_id)을 확인하세요")
        return
    for k in ("종류만", "약이름만", "종류+약이름", "복약정보 없음 · '복용하지 않음' 응답",
              "복약정보 없음 · '기타'만 (내용 미기재)", "복약정보 없음 · 문항 미응답", "복약정보 없음 · 조사표 없음"):
        print(f"   {k:<28} {form[k]:>4}명 ({form[k] / n:.0%})")

    tot_names = len(name_rows)
    rule_hit = sum(1 for r in name_rows.values() if r["규칙"])
    mfds_hit = sum(1 for r in name_rows.values() if r["식약처제품"])
    none_hit = sum(1 for r in name_rows.values() if not r["규칙"] and not r["식약처제품"])
    print(f"\n2) 기록 탭 약 이름 (서로 다른 이름 {tot_names}개)")
    if tot_names:
        print(f"   규칙(drug_food_rules) 매칭   {rule_hit:>4}개 ({rule_hit / tot_names:.0%})")
        print(f"   식약처 e약은요 제품 매칭     {mfds_hit:>4}개 ({mfds_hit / tot_names:.0%})")
        print(f"   둘 다 아님 (미매칭)          {none_hit:>4}개 ({none_hit / tot_names:.0%})")

    with_meds = form["종류만"] + form["약이름만"] + form["종류+약이름"]
    print(f"\n3) 약물 에이전트 결과 (복약 정보 있는 {with_meds}명 기준, 한 사람이 여러 항목 가능)")
    for k, v in outcome.most_common():
        print(f"   {k:<30} {v:>4}명")
    print("   자주 걸린 규칙:", ", ".join(f"{k} {v}" for k, v in fired.most_common(8)) or "없음")

    unmatched = sorted(((len(r["인원"]), k, r["예시"]) for k, r in name_rows.items() if not r["규칙"] and not r["식약처제품"]),
                       reverse=True)
    print(f"\n4) 미매칭 약 이름 상위 (인원 수 · 기록된 이름)")
    for cnt, _, ex in unmatched[:25]:
        print(f"   {cnt:>3}명  {ex}")

    out = BACKEND / "scripts" / "reports" / f"med_coverage_{a.home or 'all'}_{datetime.now():%Y%m%d_%H%M}.xlsx"
    out.parent.mkdir(parents=True, exist_ok=True)
    with pd.ExcelWriter(out) as xw:
        pd.DataFrame([{"항목": k, "인원": v, "비율": round(v / n, 3) if n else 0} for k, v in form.items()]
                     + [{"항목": f"[결과] {k}", "인원": v, "비율": round(v / with_meds, 3) if with_meds else 0}
                        for k, v in outcome.items()]).to_excel(xw, sheet_name="요약", index=False)
        pd.DataFrame([{"정규화 이름": k, "기록 예시": r["예시"], "인원": len(r["인원"]),
                       "규칙": ", ".join(sorted(r["규칙"])), "식약처 제품": r["식약처제품"],
                       "식약처 음식·복용 정보": "있음" if r["음식관련"] else "",
                       "상태": "규칙" if r["규칙"] else ("식약처" if r["식약처제품"] else "미매칭")}
                      for k, r in sorted(name_rows.items(), key=lambda kv: -len(kv[1]["인원"]))]
                     ).to_excel(xw, sheet_name="약이름별", index=False)
        pd.DataFrame([{"조사표 복용약물(종류)": k, "인원": r["인원"], "걸리는 규칙(종류)": ", ".join(sorted(r["규칙(종류)"]))}
                      for k, r in sorted(cat_rows.items(), key=lambda kv: -kv[1]["인원"])]).to_excel(xw, sheet_name="종류별", index=False)
        pd.DataFrame([{"규칙": k, "인원": v} for k, v in fired.most_common()]).to_excel(xw, sheet_name="걸린규칙", index=False)
    print(f"\n저장: {out.relative_to(BACKEND)}  (어르신 식별정보 없음)")


if __name__ == "__main__":
    main()
