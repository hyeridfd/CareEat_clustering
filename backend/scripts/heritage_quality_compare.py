# -*- coding: utf-8 -*-
"""[연구용] 헤리티지 요양원 제공 식단 vs Care-Eat 개별 식단 — 전체 영양성분 · NAR/MAR · DDS 비교 (엑셀)

    python scripts/heritage_quality_compare.py --xlsx "C:\\...\\헤리티지_식단.xlsx" --home 헤리티지
    python scripts/heritage_quality_compare.py --xlsx ... --home 헤리티지 --run <diet_runs.id>      # 이미 돌린 설계 결과
    python scripts/heritage_quality_compare.py --xlsx ... --home 헤리티지 --all-days                # Care-Eat 28일 전체 평균
    python scripts/heritage_quality_compare.py --xlsx ... --home 헤리티지 --group-map 매핑.xlsx      # 식품군 비율 직접 고친 표

  비교 (모두 '제공(배식)량' 기준 — 섭취율 미반영)
    A 헤리티지 제공 식단   엑셀의 어르신별·메뉴별 배식량 (영양값은 섭취량 기준이라 배식량 ÷ 섭취량 비율로 되돌림,
                           섭취량 0 이면 같은 식약처 식품의 g당 값) — validate_heritage.py 와 같은 방법
    B Care-Eat 공통 식단   개인화 전 1인분 그대로 (참고)
    C Care-Eat 개별 식단   대체찬·식사형태·배식량 조정 후 (어르신별)
    Care-Eat 날짜: 기본은 헤리티지 일수(5일)만큼 28일 중 무작위 추출(--seed) · --all-days 면 28일 평균
  지표 (diet/nutrition_quality.py 와 같은 정의)
    전체 영양성분 17종 · NAR = 하루 제공량 ÷ KDRI 2025 권장섭취량(1 상한, 어르신 성별·연령대)
    MAR = 단백질·칼슘·인·철·비타민 A·티아민·리보플라빈·니아신·비타민 C 의 NAR 평균 · DDS = 5개 식품군 중 최소량 이상 제공된 군 수
  DDS 식품군
    C·B  레시피 원재료(식품 DB 대분류) 중량 × 배식 비율
    A    헤리티지 엑셀에는 원재료가 없어 메뉴명·식약처 식품명 키워드로 식품군을 정하고, 칸별 비율로 원재료 g 을 추정
         (밥 0.45 · 죽 0.15 · 국 0.15 · 주찬 0.5 · 부찬 0.6 · 김치 0.9, 두 번째 군부터 절반) → '식품군_매핑' 시트에서 검토
         고친 표를 --group-map 으로 주면 그 비율을 쓴다 (열: 메뉴명, 곡류, 고기·생선·달걀·콩류, 채소류, 과일류, 우유·유제품류)
  통계: 어르신 단위 짝지은 Wilcoxon 부호순위 (C − A, B − A)
  출력: scripts/reports/헤리티지_영양품질비교_<날짜>.xlsx — 식별번호(HS…)만, 이름은 넣지 않음 (이름은 연결에만 PC 안에서 사용)
"""
from __future__ import annotations

import argparse
import json
import random
import re
import sys
from collections import defaultdict
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd

BACKEND = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND))

from diet import nutrition_quality as Q  # noqa: E402
from diet.heritage_compare import (  # noqa: E402
    COLS, SHARE, ARMS, read_heritage, slot_kind, group_map, heritage_days, careeat_quality, nar_of, analyze, link_names)


# ─────────────────────────── 실행 ───────────────────────────
def main():
    ap = argparse.ArgumentParser(description="헤리티지 vs Care-Eat 영양 품질 비교")
    ap.add_argument("--xlsx", required=True)
    ap.add_argument("--home", required=True, help="요양원 id 또는 이름 일부 (식별번호 ↔ 어르신 연결용)")
    ap.add_argument("--run", help="diet_runs.id (없으면 규칙 모드로 새로 설계)")
    ap.add_argument("--seed", type=int, default=7, help="Care-Eat 날짜 무작위 추출 시드")
    ap.add_argument("--design-seed", type=int, default=42)
    ap.add_argument("--all-days", action="store_true", help="Care-Eat 28일 전체 평균")
    ap.add_argument("--group-map", help="헤리티지 메뉴 식품군 비율 표 (식품군_매핑 시트를 고친 엑셀)")
    ap.add_argument("--out")
    a = ap.parse_args()

    raw = read_heritage(a.xlsx)
    names = raw[["식별번호", "이름"]].drop_duplicates() if "이름" in raw.columns else None
    raw = raw.drop(columns=[c for c in ("이름",) if c in raw.columns])
    gmap = group_map(raw, a.group_map)
    H, missing = heritage_days(raw, gmap)
    n_days_h = H["day"].nunique()
    print(f"(A) 헤리티지 {H['hid'].nunique()}명 × {n_days_h}일 · 메뉴 {len(gmap)}개")

    # 식별번호 ↔ Care-Eat 어르신 (이름으로 연결 — PC 안에서만, 출력에는 식별번호만)
    from dotenv import load_dotenv
    load_dotenv(BACKEND / ".env")
    from care.data import fetch_all
    from dependencies import get_supabase
    sb = get_supabase()
    homes = sb.table("nursing_homes").select("*").execute().data or []
    home = next((h for h in homes if str(h.get("id")) == a.home or a.home in str(h.get("name") or "")), None)
    if not home:
        raise SystemExit(f"요양원을 찾지 못했습니다: {a.home}")
    residents = fetch_all(sb, "elderly_residents", eq={"nursing_home_id": home["id"]})
    by_name = defaultdict(list)
    for r in residents:
        by_name[str(r.get("name") or r.get("elderly_name") or "").strip()].append(r["id"])
    hid2eid, miss = {}, []
    for _, r in (names if names is not None else pd.DataFrame(columns=["식별번호", "이름"])).iterrows():
        c = by_name.get(str(r["이름"]).strip()) or []
        if len(c) == 1:
            hid2eid[r["식별번호"]] = c[0]
        else:
            miss.append(r["식별번호"])
    print(f"연결: {len(hid2eid)}명 · 안 됨 {len(miss)}명 {miss[:10]}")

    if a.run:
        run = (sb.table("diet_runs").select("menu,result").eq("id", a.run).execute().data or [{}])[0]
        result = {**(run.get("result") or {}), "menu": run.get("menu")}
        rows = sb.table("diet_servings").select("elderly_id,meals").eq("run_id", a.run).execute().data or []
        result["servings"] = {x["elderly_id"]: x["meals"] for x in rows}
    else:
        from routers.diet import _load_ehr, _load_inputs
        from diet import pipeline as P
        res_, assess, settings, inv, pref = _load_inputs(sb, home["id"])
        ehr = _load_ehr(sb, home["id"])
        print(f"Care-Eat 설계 실행 (규칙 모드, 설계 시드 {a.design_seed}) …")
        result = P.run_design(res_, assess, settings, inv, pref, preset="standard", seed=a.design_seed, ehr=ehr,
                              selector="rule", reviewer="off", refiner="off", progress=lambda m: print("  ", m))
    summ, T, per, D, q, days, met = analyze(H, n_days_h, result, hid2eid, a)
    write(a, summ, T, per, D, q, days, gmap, missing)


def write(a, summ, T, per, D, q, days, gmap, missing):
    met = None
    label = {**{k: Q.KO[k] for k in COLS}, **{f"NAR_{k}": f"NAR {Q.KO[k].split('(')[0]}" for k in (*Q.MAR_KEYS, *Q.NAR_EXTRA)}}
    out = a.out or str(BACKEND / "scripts" / "reports" / f"헤리티지_영양품질비교_{date.today():%Y%m%d}.xlsx")
    Path(out).parent.mkdir(parents=True, exist_ok=True)
    with pd.ExcelWriter(out, engine="openpyxl") as xw:
        pd.DataFrame(summ).rename(columns=label).to_excel(xw, sheet_name="요약(평균±SD)", index=False)
        T.assign(지표=T["지표"].map(lambda k: label.get(k, k))).to_excel(xw, sheet_name="검정", index=False)
        per.rename(columns=label).round(3).to_excel(xw, sheet_name="어르신별", index=False)
        D.rename(columns=label).round(3).to_excel(xw, sheet_name="하루별", index=False)
        gmap.to_excel(xw, sheet_name="식품군_매핑(헤리티지)", index=False)
        pd.DataFrame([
            {"항목": "기준", "값": "제공(배식)량 — 섭취율 미반영"},
            {"항목": "NAR·MAR", "값": "KDRI 2025 권장섭취량(없으면 충분섭취량), 어르신 성별·연령대 · MAR = " + ", ".join(Q.KO[k] for k in Q.MAR_KEYS)},
            {"항목": "DDS", "값": "5군(곡류 · 고기·생선·달걀·콩류 · 채소류 · 과일류 · 우유·유제품류), 최소량 고체 30 g·우유 60 g"},
            {"항목": "Care-Eat 날짜", "값": "28일 전체" if a.all_days else f"{days} (시드 {a.seed})"},
            {"항목": "Care-Eat 설계", "값": a.run or f"규칙 모드 새 설계 (시드 {a.design_seed})"},
            {"항목": "헤리티지 영양값 빈칸 비율(%)", "값": json.dumps(missing, ensure_ascii=False)},
            {"항목": "Care-Eat 미량영양소 DB 비율(%)", "값": json.dumps(q.get("coverage"), ensure_ascii=False)},
            {"항목": "한계", "값": "헤리티지는 식약처 음식 DB(빈칸은 0), Care-Eat 은 레시피 원재료 × 식품 DB(가공식품 비타민 0) — DB 차이 · "
                                "헤리티지 DDS 는 메뉴명 키워드 추정(식품군_매핑 시트) · 고령친화식품 미량영양소 없음"},
            {"항목": "식별정보", "값": "식별번호만 (이름은 연결에만 사용, 저장하지 않음)"},
        ]).to_excel(xw, sheet_name="조건", index=False)
    print("\n" + pd.DataFrame(summ)[["식단", "어르신", "MAR", "DDS", "energy", "protein"]].to_string(index=False))
    print(f"\n저장: {out}")


if __name__ == "__main__":
    main()
