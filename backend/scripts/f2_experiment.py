# -*- coding: utf-8 -*-
"""f2(비용) 정의 · 식단가 · 영양 제약 비교 실험 — 'f1 통과율이 왜 떨어졌나'를 확정하기 위한 실험.

    python scripts/f2_experiment.py                         # 기본: 정의 target·cap × 식단가 8000·10000 × 영양 제약 on·off × 시드 1
    python scripts/f2_experiment.py --seeds 1 2 3           # 시드 3개 (약 3배 시간)
    python scripts/f2_experiment.py --modes over cheap target cap --budgets 6000 8000 10000

조건
  --modes       f2 정의 (diet/problem.py f2_budget)
                  over   = max(0, r−1)                        10월~11/27 (초과분만)
                  cheap  = 0.5·min(r,1) + 2·max(0, r−1)       11/28 (쌀수록 좋음)
                  target = 1.0·max(0, 0.95−r) + 2·max(0, r−1) 11/30 오전 (식단가 95~100% 목표)
                  cap    = 2·max(0, r−1) + 0.2·max(0, 0.7−r)  11/30 확정 (예산 상한, 기본)
  --budgets     끼니당 식단가(원)
  --constraint  on = 영양 f1 ≤ 0.3 실행 가능 해 우선(MOEA/D 제약 지배) · off = 예전처럼 목적만
  --seeds       난수 시드 (같은 시드 = 같은 시작점)
  --evals       평가 횟수 (기본 22,650 = 앱 '표준')

공통 조건: 같은 후보 풀(오늘 공급사 가격, 가격 없는 재료 메뉴 제외·추정 가격), KDRI 공통 기준(BaseStandard), MOEA/D 튜닝 설정.
가격은 Supabase(.env)에서 읽는다 — 못 읽으면 예전 소매 시세로 돌고 결과 표에 그렇게 적힌다.

결과: scripts/reports/f2_실험_<날짜>.xlsx  (실행별 · 조건별 평균) + 콘솔 요약
  front_f1_pass   돌려준 비지배해 중 f1 ≤ 0.3 비율 (화면의 'f1 통과 %')
  pop_f1_pass     최종 집단 전체 중 f1 ≤ 0.3 비율
  sel_*           앱이 고르는 균형 해(select_balanced)의 f1·f2·f3·f4·예산 사용률·끼니 재료비·가격 커버리지
"""
import argparse
import itertools
import os
import sys
import time
from datetime import date

HERE = os.path.dirname(os.path.abspath(__file__))
BACKEND = os.path.dirname(HERE)
sys.path.insert(0, BACKEND)
os.chdir(BACKEND)

try:
    from dotenv import load_dotenv
    load_dotenv(os.path.join(BACKEND, ".env"))
except ImportError:
    pass

import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402

from diet import moead, problem as PR  # noqa: E402
from diet import pipeline as P  # noqa: E402
from diet.base_standard import BaseStandard  # noqa: E402
from diet.moo_metrics import select_balanced  # noqa: E402

F1_PASS = 0.3


def run_one(pool, harmony, mode, budget, constraint, seed, evals):
    PR.F2_MODE = mode
    prob = P.MealPlanProblem(pool, BaseStandard(), budget, harmony=harmony)
    t = time.time()
    Xf, Ff, Xa, Fa = moead.minimize(prob, budget=evals, seed=seed, f1_cap=(F1_PASS if constraint else None))
    sec = time.time() - t
    i = select_balanced(Ff)[0]
    mt = P.plan_metrics(prob, Xf[i], Ff, Fa)
    parts = mt["objective_parts"]["f2"]
    cc = mt.get("cost_coverage") or {}
    return {
        "f2_mode": mode, "budget": budget, "constraint": "on" if constraint else "off", "seed": seed,
        "n_front": len(Ff),
        "front_f1_pass(%)": round(float((Ff[:, 0] <= F1_PASS).mean() * 100), 1),
        "pop_f1_pass(%)": round(float((Fa[:, 0] <= F1_PASS).mean() * 100), 1),
        "front_f1_min": round(float(Ff[:, 0].min()), 4),
        "sel_f1": round(float(Ff[i, 0]), 4), "sel_f2": round(float(Ff[i, 1]), 4),
        "sel_f3": round(float(Ff[i, 2]), 4), "sel_f4": round(float(Ff[i, 3]), 4),
        "sel_budget_use(%)": round(parts["예산 사용률"] * 100, 1),
        "sel_meal_cost(원)": cc.get("meal_cost"), "sel_coverage(%)": cc.get("coverage_pct"),
        "front_budget_use_range(%)": "{:.0f}~{:.0f}".format(*[v * 100 for v in _use_range(prob, Xf)]),
        "sec": round(sec, 1), "price_source": P.PRICE_INFO.get("source"), "price_date": P.PRICE_INFO.get("date"),
    }


def _use_range(prob, Xf):
    us = []
    for x in Xf:
        menus = prob.effective_menus(x)
        us.append(sum(m.get("cost", 0) or 0 for m in menus) / prob.budget)
    return min(us), max(us)


def main():
    ap = argparse.ArgumentParser(description="f2 정의 · 식단가 · 영양 제약 비교 실험")
    ap.add_argument("--modes", nargs="+", default=["target", "cap"], choices=["over", "cheap", "target", "cap"])
    ap.add_argument("--budgets", nargs="+", type=int, default=[8000, 10000])
    ap.add_argument("--constraint", nargs="+", default=["on", "off"], choices=["on", "off"])
    ap.add_argument("--seeds", nargs="+", type=int, default=[1])
    ap.add_argument("--evals", type=int, default=22650)
    ap.add_argument("--out", default=None)
    ap.add_argument("--allow-legacy", action="store_true", help="공급사 가격을 못 읽어도 예전 소매 시세로 실행")
    a = ap.parse_args()

    print("후보 풀·가격 불러오는 중…")
    pool = P.load_pool(None)
    harmony = P.harmony_table(pool)
    info = P.PRICE_INFO
    print(f"  가격: {info.get('source')} {info.get('date') or ''} · 공급사 가격 식재료 {info.get('n_prices')}개"
          + (f" · 오류: {info.get('error')}" if info.get("error") else ""))
    if info.get("source") != "supplier" and not a.allow_legacy:
        print("\n[중단] 공급사 가격을 못 읽어 예전 소매 시세로 계산됩니다 — f2 비교가 의미 없습니다.")
        print("  → backend/.env 의 SUPABASE_URL·SUPABASE_KEY 와 'pip install supabase python-dotenv' 를 확인하세요.")
        print("  → 그래도 돌리려면 --allow-legacy")
        return
    if info.get("excluded"):
        print("  후보:", " · ".join(f"{k} {v['after']}" for k, v in info["excluded"].items() if k != "간식"))

    conds = list(itertools.product(a.modes, a.budgets, a.constraint, a.seeds))
    print(f"실행 {len(conds)}회 (평가 {a.evals:,}회씩)")
    rows = []
    for k, (mode, budget, con, seed) in enumerate(conds, 1):
        r = run_one(pool, harmony, mode, budget, con == "on", seed, a.evals)
        rows.append(r)
        print(f"  [{k}/{len(conds)}] f2={mode:<6} 식단가={budget:>6,} 제약={con:<3} 시드={seed} → "
              f"f1 통과 {r['front_f1_pass(%)']:>5}% · 선택 f1 {r['sel_f1']:.3f} · 예산 사용 {r['sel_budget_use(%)']}% "
              f"· 끼니 {r['sel_meal_cost(원)']}원 · {r['sec']}초")

    df = pd.DataFrame(rows)
    keys = ["f2_mode", "budget", "constraint"]
    num = ["front_f1_pass(%)", "pop_f1_pass(%)", "front_f1_min", "sel_f1", "sel_f2", "sel_f3", "sel_f4",
           "sel_budget_use(%)", "sel_meal_cost(원)", "sel_coverage(%)", "n_front", "sec"]
    summ = df.groupby(keys)[num].mean().round(3).reset_index()
    print("\n[조건별 평균]")
    print(summ[keys + ["front_f1_pass(%)", "sel_f1", "sel_budget_use(%)", "sel_meal_cost(원)", "sel_f3", "sel_f4"]].to_string(index=False))

    out = a.out or os.path.join(HERE, "reports", f"f2_실험_{date.today():%Y%m%d}.xlsx")
    os.makedirs(os.path.dirname(out), exist_ok=True)
    with pd.ExcelWriter(out, engine="openpyxl") as xw:
        summ.to_excel(xw, sheet_name="조건별_평균", index=False)
        df.to_excel(xw, sheet_name="실행별", index=False)
        pd.DataFrame([{"항목": k, "값": str(v)} for k, v in {
            "가격": f"{info.get('source')} {info.get('date') or ''}", "평가 횟수": a.evals, "기준": "KDRI 공통 기준(BaseStandard)",
            "알고리즘": "MOEA/D (기준 방향 91/120 · T 30 · 변이 1)", "f1 통과 기준": F1_PASS,
            "후보 제외": info.get("excluded"), "가격 추정": info.get("impute")}.items()]).to_excel(xw, sheet_name="조건", index=False)
    print(f"\n저장: {out}")


if __name__ == "__main__":
    main()
