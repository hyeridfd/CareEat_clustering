# -*- coding: utf-8 -*-
"""[비교 실험 · 민감도] 가격·포장 가정을 바꿔도 모델 순위(M3 > M1 > M2HP ≥ M2H)가 유지되는가

    python scripts/sensitivity_compare.py                     # 7일 · 시나리오 9개 · M1 M2H M2HP M3
    python scripts/sensitivity_compare.py --days 3 --scenarios 기준 제품가격x1.2

공통 식단(MOEA/D)과 어르신은 한 번만 만들고, 시나리오마다 가격·포장만 바꿔 같은 채점(personalization_compare.evaluate)으로 비교한다.
  기준                 personalization_compare 와 같은 설정
  제품가격x0.8 / x1.2   모든 대체 제품 포장 가격 ±20%
  메뉴재료비x0.8 / x1.2 공통 메뉴 재료비(공급사 가격) ±20%
  추정가격x0.5 / x1.5   가격이 없어 같은 칸 중앙값으로 추정한 제품만 ×0.5 · ×1.5
  포장3인분 / 포장10인분 내용량을 몰라 5인분으로 가정한 제품(pack_estimated)을 3인분 · 10인분으로
  ※ M2H 의 대체 선택은 가격·포장을 보지 않으므로 한 번만 풀고 채점만 다시 한다 (M2HP 후처리는 포장 인분에 따라 다시)
  ※ M1 은 제품을 쓰지 않으므로 메뉴 재료비 시나리오에서만 다시 푼다
결과: scripts/reports/민감도_<날짜>.xlsx — 시나리오×모델 요약 · 순위 유지 여부 · M3 대비 차이
"""
from __future__ import annotations

import argparse
import os
import sys
import time
from collections import Counter
from datetime import date

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

import pandas as pd  # noqa: E402

from scripts import personalization_compare as PC  # noqa: E402

SCENARIOS = {
    "기준": {},
    "제품가격x0.8": {"price_scale": 0.8}, "제품가격x1.2": {"price_scale": 1.2},
    "메뉴재료비x0.8": {"menu_scale": 0.8}, "메뉴재료비x1.2": {"menu_scale": 1.2},
    "추정가격x0.5": {"imputed_scale": 0.5}, "추정가격x1.5": {"imputed_scale": 1.5},
    "포장3인분": {"pack_assume": 3}, "포장10인분": {"pack_assume": 10},
}
KEYCOLS = ["끼니 충족률 평균(%)", "조정불가 비율(%)", "안전 위반 칸(합계)", "최종검증 통과율(%)", "1인 하루 비용(원)", "  대체 제품(원)",
           "끼니당 제품 종류", "남은 인분(폐기)", "폐기율(%)", "실행시간(초)"]


def _menus(ctx):
    seen, out = set(), []
    for m in list(ctx.idx.values()) + list(ctx.mf_items.values()):
        if isinstance(m, dict) and id(m) not in seen:
            seen.add(id(m)); out.append(m)
    return out


def main():
    ap = argparse.ArgumentParser(description="민감도 분석 — 가격·포장 가정")
    ap.add_argument("--days", type=int, default=7)
    ap.add_argument("--scenarios", nargs="+", default=list(SCENARIOS), choices=list(SCENARIOS))
    ap.add_argument("--models", nargs="+", default=["M1", "M2H", "M2HP", "M3"])
    ap.add_argument("--eps", type=float, default=0.005)
    ap.add_argument("--eps2", type=float, default=0.01)
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--evals", type=int, default=22650)
    ap.add_argument("--budget", type=int, default=None)
    ap.add_argument("--out", default=None)
    a = ap.parse_args()
    order = ["F1", "F2", "F3"]
    PC.PE.POLICY = "target1"
    PC.SA.FORCE_ONE_FOR_TARGET = True

    print("공통 식단·어르신 준비 중 (MOEA/D) …")
    ps, src = PC.load_inputs(a.days, a.seed, a.evals, a.budget)
    ctx = PC.Ctx(ps)
    print(f"  어르신 {len(ctx.patients)}명 · {len(ctx.records)}끼 · 가격 {src} · 시나리오 {len(a.scenarios)}개")
    menus = _menus(ctx)
    cost0 = {id(m): m.get("cost") for m in menus}

    t = time.time()
    m2h = PC.run_m2h(ctx) if ("M2H" in a.models or "M2HP" in a.models) else None
    t_m2h = time.time() - t
    m1_plan, m1_time = None, 0.0

    rows = []
    for sc in a.scenarios:
        kw = SCENARIOS[sc]
        ms = kw.get("menu_scale", 1.0)
        for m in menus:
            c = cost0[id(m)]
            m["cost"] = (c * ms) if isinstance(c, (int, float)) else c
        ctx.prices = PC.product_prices(kw.get("price_scale", 1.0), kw.get("imputed_scale", 1.0), kw.get("pack_assume"))
        print(f"\n[{sc}]")
        for mdl in a.models:
            t = time.time()
            if mdl == "M1":
                if m1_plan is None or ms != 1.0:
                    plan, st = PC.run_milp(ctx, 0, "m1", order, a.eps, a.eps2)
                    secs = time.time() - t
                    if ms == 1.0:
                        m1_plan, m1_time = (plan, st), secs
                else:
                    (plan, st), secs = m1_plan, m1_time
            elif mdl == "M2H":
                plan, st, secs = m2h, Counter(), t_m2h
            elif mdl == "M2HP":
                plan, st = PC.run_m2hp(ctx, m2h, a.eps), Counter()
                secs = time.time() - t + t_m2h
            elif mdl == "M3":
                plan, st = PC.run_milp(ctx, 1, "m3", order, a.eps, a.eps2)
                secs = time.time() - t
            else:
                continue
            s, _, _ = PC.evaluate(ctx, plan, mdl, secs, st)
            rows.append({"시나리오": sc, **{k: s[k] for k in ["모델"] + KEYCOLS}})
            print(f"  {mdl:<5} 충족률 {s['끼니 충족률 평균(%)']}% · 조정불가 {s['조정불가 비율(%)']}% · 최종검증 {s['최종검증 통과율(%)']}% · "
                  f"1인 하루 {s['1인 하루 비용(원)']:,}원 · 폐기율 {s['폐기율(%)']}% · {s['실행시간(초)']}초")
    for m in menus:
        m["cost"] = cost0[id(m)]
    from diet import pipeline as P
    P.ps_end(ps)

    R = pd.DataFrame(rows)
    # 순위 유지: 시나리오마다 최종검증 통과율·비용 순위, M3 이 1위인지
    rank, diff = [], []
    for sc, g in R.groupby("시나리오", sort=False):
        g = g.set_index("모델")
        by_fc = list(g["최종검증 통과율(%)"].sort_values(ascending=False).index)
        by_cost = list(g["1인 하루 비용(원)"].sort_values().index)
        rank.append({"시나리오": sc, "최종검증 순위": " > ".join(by_fc), "비용 순위(낮은 순)": " < ".join(by_cost),
                     "M3 최종검증 1위": by_fc[0] == "M3" if "M3" in g.index else None})
        if "M3" in g.index:
            for mdl in g.index:
                if mdl == "M3":
                    continue
                diff.append({"시나리오": sc, "비교": f"M3 − {mdl}",
                             "최종검증(%p)": round(g.at["M3", "최종검증 통과율(%)"] - g.at[mdl, "최종검증 통과율(%)"], 1),
                             "조정불가(%p)": round(g.at["M3", "조정불가 비율(%)"] - g.at[mdl, "조정불가 비율(%)"], 1),
                             "1인 하루 비용(원)": int(g.at["M3", "1인 하루 비용(원)"] - g.at[mdl, "1인 하루 비용(원)"]),
                             "폐기율(%p)": round(g.at["M3", "폐기율(%)"] - g.at[mdl, "폐기율(%)"], 1)})
    K, Dd = pd.DataFrame(rank), pd.DataFrame(diff)
    print("\n" + K.to_string(index=False))
    if len(Dd):
        print("\n" + Dd.to_string(index=False))
    out = a.out or os.path.join(HERE, "reports", f"민감도_{date.today():%Y%m%d}.xlsx")
    os.makedirs(os.path.dirname(out), exist_ok=True)
    with pd.ExcelWriter(out, engine="openpyxl") as xw:
        R.to_excel(xw, sheet_name="시나리오별_요약", index=False)
        K.to_excel(xw, sheet_name="순위_유지", index=False)
        Dd.to_excel(xw, sheet_name="M3_대비_차이", index=False)
        pd.DataFrame([{"시나리오": k, "설정": str(v) or "기준"} for k, v in SCENARIOS.items() if k in a.scenarios]
                     + [{"시나리오": "공통", "설정": f"{a.days}일 · 어르신 {len(ctx.patients)}명 · 가격 {src} · 정책 target1"}]) \
            .to_excel(xw, sheet_name="조건", index=False)
    print(f"\n저장: {out}")


if __name__ == "__main__":
    main()
