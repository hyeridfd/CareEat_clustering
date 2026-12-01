# -*- coding: utf-8 -*-
"""[비교 실험 · 규모 확장] 어르신 수가 늘면 정확해(M3) 실행 시간이 어떻게 되는가

    python scripts/scale_compare.py                          # 3일 · 42 · 100 · 200명 · M1 M3
    python scripts/scale_compare.py --days 7 --sizes 42 84 168

어르신은 검증 시나리오 42명을 복제해 늘린다 (복제본 ID = <원본>_c1, _c2 …, 식별정보 없음).
  복제본마다 목표 열량·열량 범위·개인 배식 비율을 0.9~1.1배로 흔들어 같은 사람이 그대로 겹치지 않게 한다 (seed 고정).
  식사형태(죽식 등) 대체 칸도 원본 그대로 복사한다.
M2H(현재 시스템)는 파이프라인 전체를 다시 돌려야 해서 여기서는 빼고, 정확해 쪽(M1·M3)의 시간과 결과만 잰다.
끼니마다 걸린 시간(평균·최대)도 기록한다 — 시설 운영에서는 '한 끼 계획에 몇 초'가 중요하다.
결과: scripts/reports/규모확장_<날짜>.xlsx
"""
from __future__ import annotations

import argparse
import copy
import os
import random
import sys
import time
from datetime import date

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402

from scripts import personalization_compare as PC  # noqa: E402


def scale(ctx, base, n, seed):
    rng = random.Random(seed)
    pats, p0, tgt = [], dict(ctx.p0), dict(ctx.target)
    over = dict(ctx.mf_over)
    for i in range(n):
        src = base[i % len(base)]
        if i < len(base):
            pats.append(src)
            continue
        p = copy.deepcopy(src)
        p.name = f"{src.name}_c{i // len(base)}"
        f = rng.uniform(0.9, 1.1)
        if getattr(p, "target_energy", None):
            p.target_energy = p.target_energy * f
        c = p.constraint
        for att in ("energy_min", "energy_max"):
            if getattr(c, att, None):
                setattr(c, att, getattr(c, att) * f)
        p0[p.name] = p0[src.name] * f
        tgt[p.name] = tgt[src.name]
        pre = src.name + "||"
        for k, x in ctx.mf_over.items():
            if k.startswith(pre):
                over[p.name + "||" + k[len(pre):]] = x
        pats.append(p)
    ctx.patients, ctx.p0, ctx.target, ctx.mf_over = pats, p0, tgt, over


def main():
    ap = argparse.ArgumentParser(description="규모 확장 — 어르신 수별 실행 시간")
    ap.add_argument("--days", type=int, default=3)
    ap.add_argument("--sizes", nargs="+", type=int, default=[42, 100, 200])
    ap.add_argument("--models", nargs="+", default=["M1", "M3"], choices=["M1", "M3"])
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
    base = list(ctx.patients)
    base_state = (dict(ctx.p0), dict(ctx.target), dict(ctx.mf_over))
    print(f"  시나리오 어르신 {len(base)}명 · {len(ctx.records)}끼 · 가격 {src}")

    meal_t = []
    orig = PC.PE.solve_meal

    def timed(*args, **kw):
        t = time.time()
        out = orig(*args, **kw)
        meal_t.append(time.time() - t)
        return out
    PC.PE.solve_meal = timed

    rows = []
    for n in a.sizes:
        ctx.p0, ctx.target, ctx.mf_over = (dict(x) for x in base_state)
        scale(ctx, base, n, a.seed)
        n_target = sum(1 for p in ctx.patients if ctx.target[p.name])
        for mdl in a.models:
            meal_t.clear()
            t = time.time()
            plan, st = PC.run_milp(ctx, 0 if mdl == "M1" else 1, "m1" if mdl == "M1" else "m3", order, a.eps, a.eps2)
            secs = time.time() - t
            s, _, _ = PC.evaluate(ctx, plan, mdl, secs, st)
            mt = np.array(meal_t) if meal_t else np.zeros(1)
            rows.append({"어르신 수": n, "대상 어르신(제품 의무)": n_target, "모델": mdl, "끼니 수": len(ctx.records),
                         "전체 시간(초)": round(secs, 1), "끼니당 평균(초)": round(float(mt.mean()), 2),
                         "끼니당 최대(초)": round(float(mt.max()), 2), "28일 환산(분)": round(float(mt.mean()) * 84 / 60, 1),
                         **{k: s[k] for k in ["끼니 충족률 평균(%)", "조정불가 비율(%)", "안전 위반 칸(합계)", "최종검증 통과율(%)", "1인 하루 비용(원)",
                                              "끼니당 제품 종류", "폐기율(%)"]}})
            r = rows[-1]
            print(f"  {n:>4}명 {mdl}: 끼니당 평균 {r['끼니당 평균(초)']}초 · 최대 {r['끼니당 최대(초)']}초 · 28일 환산 {r['28일 환산(분)']}분 · "
                  f"충족률 {r['끼니 충족률 평균(%)']}% · 최종검증 {r['최종검증 통과율(%)']}% · 폐기율 {r['폐기율(%)']}%")
    PC.PE.solve_meal = orig
    from diet import pipeline as P
    P.ps_end(ps)

    R = pd.DataFrame(rows)
    print("\n" + R.to_string(index=False))
    out = a.out or os.path.join(HERE, "reports", f"규모확장_{date.today():%Y%m%d}.xlsx")
    os.makedirs(os.path.dirname(out), exist_ok=True)
    with pd.ExcelWriter(out, engine="openpyxl") as xw:
        R.to_excel(xw, sheet_name="규모별", index=False)
        pd.DataFrame([{"항목": "어르신", "값": f"시나리오 {len(base)}명 복제 (목표 열량·배식 비율 0.9~1.1배, seed {a.seed})"},
                      {"항목": "일수", "값": a.days}, {"항목": "가격 출처", "값": src},
                      {"항목": "풀이", "값": "personalization_compare 의 정확해 (열거 + 포장 MILP, HiGHS)"}]) \
            .to_excel(xw, sheet_name="조건", index=False)
    print(f"\n저장: {out}")


if __name__ == "__main__":
    main()
