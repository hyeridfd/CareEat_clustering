# -*- coding: utf-8 -*-
"""[비교 실험] 개인화(배식량·대체찬) 방식 M0 ~ M3 — 같은 공통 식단·같은 어르신·같은 채점으로 비교

    python scripts/personalization_compare.py                       # 시나리오 어르신 42명 · 7일 · M0 M1 M2H M2 M3
    python scripts/personalization_compare.py --days 28 --k 0 1 2   # M3 를 끼니당 대체 한도 k = 0,1,2 로 (B 실험)
    python scripts/personalization_compare.py --order F1,F3,F2      # 목적 순서 바꿔 보기 (기본 F1,F2,F3)

모델
  M0   공통 식단 그대로 (모든 칸 1인분, 대체 없음)
  M1   배식량만 MILP (8단계 배식 단계, 대체 없음)
  M2H  현재 Care-Eat — 대체찬 탐욕 교체(substitute_agent) → 배식량 이산 국소탐색(serving_agent._batch_discrete)
  M2HP 공정 비교용 휴리스틱 — M2H 결과에 포장 반영 후처리: ① 끼니 안에서 덜 쓰인 제품을 더 많이 쓰인 같은 칸 제품으로
       몰아주기(F1 이 허용 오차 안에서 나빠지지 않을 때) ② 개봉 포장의 남는 인분을 대체 없는 어르신에게 나눠 주기(같은 조건)
  M2   순차 MILP — M1 을 먼저 풀고, 그래도 기준을 못 맞춘 대상 어르신에게만 대체 허용해 다시 MILP
  M3   동시 MILP — 배식량과 대체찬을 끼니마다 시설 전체 어르신에 대해 한 번에

M1·M2·M3 은 '정확해'로 푼다 (끼니 하나 × 어르신 전체, 근사·시간 제한 없음)
  · 어르신마다 배식 단계 × 대체 패턴을 완전 열거 → 끼니당 제품 종류 집합 S(≤2종)를 모두 열거 (S 가 정해지면 F1 은 어르신별 독립)
  · F1 최소인 S 마다 포장 MILP(scipy.optimize.milp = HiGHS)로 F2 → F3   ※ 처음엔 전체를 하나의 MILP 로 풀었으나
    어르신 42명을 묶으면 60초 안에 격차가 55% 남아(개별로는 즉시 최적) 이 분해 방식으로 바꿈 — 결과는 같은 문제의 최적해
M3 문제
  결정변수   z[어르신, 칸, 선택지] ∈ {0,1}  선택지 = (공통 메뉴, 배식 단계 0·0.25·…·2) 또는 (대체 제품, 1인분)
             y[제품] ∈ {0,1}  이 끼니에 쓰는 제품 ·  q[제품] ∈ ℤ≥0  해동(개봉)하는 포장 수 (1포장 = 5인분)
  제약       칸마다 선택지 하나 · 대체는 1인당 최대 k칸 · 같은 제품을 한 어르신에게 두 칸 금지
             끼니당 제품 최대 2종(Σy ≤ 2) · 5·q ≥ 제공 인분 · 포장은 대상 어르신(당뇨·고혈압·치매·안전 사유)이 있을 때만 개봉 (q ≤ 대상 수령 인분)
             피할 식재료 제품 제외 · 14일 안 같은 제품 반복 금지(안전 사유 3일)
             나트륨·당류·포화지방·지방 상한, 단백질 하한(신장질환은 상한), 열량 범위 — 위반량 변수에 큰 벌점(못 맞추면 '조정불가')
  목적 (사전식, 기본 F1 → F2 → F3; 앞 목적의 최적값에서 허용 오차 안에서만 다음 목적을 최소화)
    F1 영양 적합   기준 위반(×1e4) + 부족·범위 이탈(지방·식이섬유·칼륨 하한, 탄수화물 범위 ×3) + 목표 열량 |차이|(×10)
                   + 치매 뇌건강 식재료 없는 끼니(0.3)   ※ 모두 기준값으로 나눈 상대값
    F2 총비용      공통 메뉴 재료비 × 배식 단계 + 대체 제품 포장 가격(부가세 ×1.1) × 개봉 포장 수
    F3 메뉴 유지   표준 배식량에서 벗어난 정도(나트륨 가중, 배식 에이전트와 같은 식) + 대체 1칸당 1
                   + 남는 인분(해동 후 폐기) 1인분당 2  ← 대체 1칸 벌점보다 크게: 개봉한 포장은 그 끼니에 최대한 소진
  남는 인분 소진: 개봉한 포장의 남는 인분은 같은 끼니의 다른 어르신(비대상 포함, 피할 식재료 없을 때)에게 줄 수 있다.
                  F2 에서는 추가 비용 0, F3 에서 '남김' 벌점 > '대체' 벌점 → 영양을 해치지 않으면 나눠 준다.

채점 (모든 모델 같은 함수)
  끼니 기준 충족률(열량 범위·단백질·나트륨·당류·포화지방·지방 상한·식이섬유·칼륨·탄수화물 범위 중 해당 항목)
  조정불가 비율(반드시 지킬 기준 하나라도 0.1% 넘게 어긋난 끼니) · 어르신별 평균·최저·하위 10%
  1인 하루 비용 · 1인 하루 대체 수 · 끼니당 제품 종류 · 개봉 포장 · 남은 인분(폐기율 = 남은 인분 ÷ 개봉 인분) · 실행시간 · MILP 상태
  [12/1] 독립 결과 지표 = 최종 검증 통과율(diet.final_check — 어느 모델도 직접 최적화하지 않는 기준):
         당뇨·고혈압 끼니마다 식약처 식단형 식사관리식품 규격 · 그 외 하루마다 KDRI 2025 (신장질환 제외)
  [12/1] 통계: 어르신 단위 짝지은 Wilcoxon 부호순위 검정(M3 대 각 모델) — 충족률·최종 검증 통과율 → '검정' 시트
결과: scripts/reports/개인화비교_<날짜>.xlsx  (어르신 ID 는 시나리오 ID 만)
"""
from __future__ import annotations

import argparse
import json
import math
import os
import sys
import time
from collections import Counter, defaultdict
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
from scipy.optimize import Bounds, LinearConstraint, milp  # noqa: E402
from scipy.sparse import csr_matrix  # noqa: E402

from diet import serving_agent as SV  # noqa: E402
from diet import substitute_agent as SA  # noqa: E402
from diet import final_check as FC  # noqa: E402

# [2026-12-01] 정확해 풀이(M1·M2·M3)와 공용 정의는 운영 모듈 diet/personalize_exact.py 로 옮김 — 실험과 운영이 같은 코드
from diet import personalize_exact as PE  # noqa: E402
from diet.personalize_exact import (  # noqa: E402,F401
    SLOTS, CAT, LEVELS, KEYS, CAPS, VAT, PACK_DEFAULT, H, W_NUT, W_ENERGY, W_DEM, W_SUB, W_LEFT, TOL, P_MISS,
    v, product_prices, Ctx, nutrients, criteria, _brain, meal_f1,
    _f1_vec, _lexi_pick, resident_options, record_pick, solve_meal, _pack_milp, run_milp,
)

# ─────────────────────────── 입력 ───────────────────────────
def load_inputs(days: int, seed: int, evals: int, budget):
    from scripts.validate_scenarios import scenario_inputs
    from diet import moead, pipeline as P
    from diet.base_standard import BaseStandard
    from diet.moo_metrics import select_balanced
    scen = json.load(open(os.path.join(BACKEND, "diet", "data", "validation_scenarios.json"), encoding="utf-8"))["scenarios"]
    res, ass, st, ehr = scenario_inputs(scen)
    profiles, meta, _ = P.build_profiles(res, ass, st, ehr)
    P.apply_agents(profiles, refiner="off", agent_mode="rule")
    P._sync_meta(profiles, meta)
    pool = P.load_pool(None)
    prob = P.MealPlanProblem(pool, BaseStandard(), P.budget_of(budget), harmony=P.harmony_table(pool))
    Xf, Ff, _, _ = moead.minimize(prob, budget=evals, seed=seed)
    records = P.menu_records(prob, Xf[select_balanced(Ff)[0]])
    dayset = sorted({r["일차"] for r in records}, key=SA._day_no)[:days]
    records = [r for r in records if r["일차"] in dayset]
    ps = P.ps_meal_form(P.ps_begin(pool, records, profiles))
    return ps, P.PRICE_INFO.get("source")


# ─────────────────────────── 채점 (모든 모델 공통) ───────────────────────────
def evaluate(ctx: Ctx, plan: dict, model: str, secs: float, status: Counter) -> tuple[dict, pd.DataFrame, dict]:
    """plan: {(어르신, 일차, 끼니): {"items": {칸: 메뉴}, "levels": {칸: 단계}, "subs": [(칸, 제품명)]}}
    → (요약, 끼니별 표, {어르신: 최종 검증 통과율})"""
    rows, prod_use, by_res = [], defaultdict(Counter), defaultdict(list)
    for (pid, d, m), x in plan.items():
        p = next(pp for pp in ctx.patients if pp.name == pid)
        n = nutrients(x["items"], x["levels"])
        cr, hard = criteria(p, n)
        base_cost = sum(v((x["items"].get(s) or {}).get("cost")) * x["levels"].get(s, 0)
                        for s in SLOTS if not (x["items"].get(s) or {}).get("is_product"))
        for _, nm in x["subs"]:
            prod_use[(d, m)][nm] += 1
        p0 = ctx.p0[pid]
        served = [s for s in SLOTS if x["items"].get(s) and not (x["items"][s] or {}).get("is_product")]
        brain = _brain(x["items"], x["levels"])
        f1 = float(_f1_vec(p, np.array([[n[k] for k in KEYS]]), np.array([brain]))[0])
        by_res[pid].append({"일차": d, "끼니": m, **{col: n.get(k, 0) for k, col in FC.COL.items()}})
        hit = {s: bool(getattr(p, "avoid", None) and x["items"].get(s) and SA.safety_hits(x["items"][s], p)) for s in SLOTS}
        unsafe_n = sum(1 for s in SLOTS if hit[s] and x["levels"].get(s, 0) > 0)          # 피할 식재료 칸을 그대로 줌
        omit_n = sum(1 for s in SLOTS if hit[s] and x["levels"].get(s, 0) == 0)           # 안전 때문에 뺀 칸
        rows.append({"어르신": pid, "일차": d, "끼니": m, "충족률": sum(cr.values()) / max(len(cr), 1) * 100, "안전위반칸": unsafe_n, "안전제외칸": omit_n,
                     "F1": f1, "미배식칸": sum(1 for s in served if x["levels"].get(s, 0) == 0),
                     "배식변경": float(np.mean([abs(x["levels"].get(s, 0) - p0) for s in served])) if served else 0.0,
                     "조정불가": not hard, "대체수": len(x["subs"]), "공통메뉴비": base_cost,
                     "열량": n["energy"], "단백질": n["protein"], "나트륨": n["sodium"]})
    df = pd.DataFrame(rows)
    packs = left = opened = prod_cost = n_types = 0
    for (d, m), cnt in prod_use.items():
        n_types += len(cnt)
        for nm, k in cnt.items():
            price, serv = ctx.pack(nm)
            q = math.ceil(k / serv)
            packs += q
            opened += q * serv
            left += q * serv - k
            prod_cost += (price or 0) * q
    n_meals = len({(d, m) for _, d, m in plan})
    n_res = len(ctx.patients)
    n_days = len({d for _, d, _ in plan})
    per = df.groupby("어르신")["충족률"].mean()
    fc = FC.check(dict(by_res), ctx.patients)
    fs = fc["summary"]
    fc_units = sum((fs.get(k) or {}).get("단위", 0) for k in ("meal", "day"))
    fc_pass = sum((fs.get(k) or {}).get("통과", 0) for k in ("meal", "day"))
    fc_res = {pid: r.get("pass_rate") for pid, r in fc["residents"].items() if r.get("pass_rate") is not None}
    summ = {
        "모델": model, "어르신": n_res, "일수": n_days,
        "끼니 충족률 평균(%)": round(df["충족률"].mean(), 1),
        "어르신 충족률 최저(%)": round(per.min(), 1), "어르신 충족률 하위10%(%)": round(per.quantile(0.1), 1),
        "조정불가 비율(%)": round(df["조정불가"].mean() * 100, 1),
        "안전 위반 칸(합계)": int(df["안전위반칸"].sum()),
        "안전 때문에 뺀 칸(합계)": int(df["안전제외칸"].sum()),
        "최종검증 통과율(%)": round(fc_pass / fc_units * 100, 1) if fc_units else None,
        "  끼니·식약처 규격(당뇨·고혈압)(%)": (fs.get("meal") or {}).get("통과율"),
        "  하루·KDRI(그 외)(%)": (fs.get("day") or {}).get("통과율"),
        "  자주 어긋난 항목": " | ".join(f"{lab}: " + "; ".join(f"{k} {c}" for k, c in list(((fs.get(kd) or {}).get("자주 어긋난 항목") or {}).items())[:3])
                                     for kd, lab in (("meal", "끼니"), ("day", "하루")) if fs.get(kd)),
        "F1 영양 목적 평균": round(df["F1"].mean(), 4),
        "배식 변경 평균(|단계−개인비율|)": round(df["배식변경"].mean(), 3),
        "미배식 칸(1인 하루)": round(df["미배식칸"].sum() / n_res / n_days, 2),     # 안전 때문에 뺀 칸 포함
        "1인 하루 비용(원)": round((df["공통메뉴비"].sum() + prod_cost) / n_res / n_days),
        "  공통 메뉴(원)": round(df["공통메뉴비"].sum() / n_res / n_days),
        "  대체 제품(원)": round(prod_cost / n_res / n_days),
        "1인 하루 대체 수": round(df["대체수"].sum() / n_res / n_days, 2),
        "끼니당 제품 종류": round(n_types / n_meals, 2),
        "개봉 포장": packs, "남은 인분(폐기)": left,
        "폐기율(%)": round(left / opened * 100, 1) if opened else 0.0,        # 남은 인분 ÷ 개봉 인분 (제품별 포장 인분)
        "실행시간(초)": round(secs, 1),
        "MILP 상태": ", ".join((f"{k} {c}" if c else k) for k, c in status.items()) if status else "-",
    }
    df.insert(0, "모델", model)
    return summ, df, fc_res


# ─────────────────────────── M0 · M2H ───────────────────────────
def run_m0(ctx: Ctx) -> dict:
    plan = {}
    for r in ctx.records:
        for p in ctx.patients:
            items = ctx.base_items(p, r)
            plan[(p.name, r["일차"], r["끼니"])] = {"items": items, "levels": {s: 1.0 if items.get(s) else 0 for s in SLOTS},
                                                   "subs": []}
    return plan


def run_m2h(ctx: Ctx) -> dict:
    from diet import pipeline as P
    ps = P.ps_substitute(ctx.ps)
    personal, sp = ps["personal"], ps["sub_products"]
    rows, keys, items_of, subs_of = [], [], {}, {}
    for r in ctx.records:
        for p in ctx.patients:
            k = f"{p.name}||{r['일차']}||{r['끼니']}"
            items = ctx.base_items(p, r)
            subs = []
            for slot, nm in (personal.get(k) or {}).items():
                prod = sp.get(nm)
                if prod and prod.get("is_product"):
                    items[slot] = prod
                    subs.append((slot, nm))
            mbs = {s: (items.get(s) or {}) for s in SLOTS}
            rows.append((p, mbs, ctx.p0[p.name]))
            keys.append((p.name, r["일차"], r["끼니"]))
            items_of[keys[-1]], subs_of[keys[-1]] = items, subs
    plan = {}
    for key, (ratios, _) in zip(keys, SV._batch_discrete(rows)):
        plan[key] = {"items": items_of[key], "levels": {s: float(ratios.get(s, 0)) for s in SLOTS}, "subs": subs_of[key]}
    return plan


def run_m2hp(ctx: Ctx, base_plan: dict, eps: float = 0.005) -> dict:
    """[12/1] 공정 비교용 — M2H 결과 + 포장 반영 후처리 (탐욕, 끼니 단위)
    ① 몰아주기: 끼니 안에서 덜 쓰인 제품 → 더 많이 쓰인 같은 칸 제품 (안전·3일 반복 금지, F1 이 (1+eps) 안)
       — 옮길 때마다 Σ(제품별 사용 수²)가 커지므로 반드시 끝난다
    ② 남는 인분 나눠 주기: 개봉 포장의 남는 인분을 대체가 없는 어르신에게 (안전·14일 반복 금지, 같은 칸 종류,
       F1 이 (1+eps) 안에서 나빠지지 않는 사람 중 F1 변화가 가장 좋은 사람부터) — M3 의 '남는 인분 소진'과 같은 규칙"""
    plan = {k: {"items": dict(x["items"]), "levels": dict(x["levels"]), "subs": list(x["subs"])} for k, x in base_plan.items()}
    byname = {pr["menu_name"]: (cat, pr) for cat, lst in ctx.products.items() for pr in lst}
    pat = {p.name: p for p in ctx.patients}
    last = defaultdict(dict)

    def fresh(pid, nm, day, gap):
        return not (nm in last[pid] and day - last[pid][nm] < gap)

    for r in ctx.records:
        d, m = r["일차"], r["끼니"]
        day = SA._day_no(d)
        keys = [(p.name, d, m) for p in ctx.patients]
        moved = True
        while moved:                                             # ① 몰아주기
            moved = False
            cnt = Counter(nm for k in keys for _, nm in plan[k]["subs"])
            for k in keys:
                x, p = plan[k], pat[k[0]]
                for j, (s, nm) in enumerate(x["subs"]):
                    f0 = meal_f1(p, x["items"], x["levels"])
                    for nm2, c2 in cnt.most_common():
                        if c2 <= cnt[nm]:
                            break
                        cat2, pr2 = byname.get(nm2, (None, None))
                        if pr2 is None or cat2 != SA.REPLACEABLE.get(s) or SA.safety_hits(pr2, p) \
                                or any(n_ == nm2 for _, n_ in x["subs"]) or not fresh(p.name, nm2, day, SA.FORCED_NO_REPEAT_DAYS):
                            continue
                        it2 = dict(x["items"]); it2[s] = pr2
                        if meal_f1(p, it2, x["levels"]) <= f0 * (1 + eps) + 1e-6:
                            x["items"] = it2; x["subs"][j] = (s, nm2); moved = True
                            break
                    if moved:
                        break
                if moved:
                    break
        cnt = Counter(nm for k in keys for _, nm in plan[k]["subs"])
        for nm, kk in cnt.items():                               # ② 남는 인분 나눠 주기
            cat, pr = byname.get(nm, (None, None))
            if pr is None:
                continue
            _, serv = ctx.pack(nm)
            left = math.ceil(kk / serv) * serv - kk
            while left > 0:
                best = None
                for k in keys:
                    x, p = plan[k], pat[k[0]]
                    if x["subs"] or SA.safety_hits(pr, p) or not fresh(p.name, nm, day, SA.NO_REPEAT_DAYS):
                        continue
                    f0 = meal_f1(p, x["items"], x["levels"])
                    for s, c in SA.REPLACEABLE.items():
                        mm = x["items"].get(s)
                        if c != cat or not mm or mm.get("one_dish") or mm.get("is_product") or v(mm.get("weight")) <= 0:
                            continue
                        it2 = dict(x["items"]); it2[s] = pr
                        lv2 = dict(x["levels"]); lv2[s] = 1.0
                        f = meal_f1(p, it2, lv2)
                        if f <= f0 * (1 + eps) + 1e-6 and (best is None or f - f0 < best[0]):
                            best = (f - f0, k, s, it2, lv2)
                if best is None:
                    break
                _, k, s, it2, lv2 = best
                plan[k]["items"], plan[k]["levels"] = it2, lv2
                plan[k]["subs"].append((s, nm))
                left -= 1
        for k in keys:
            for _, nm in plan[k]["subs"]:
                last[k[0]][nm] = day
    return plan


def paired_tests(fc_by_model: dict, per_res: pd.DataFrame, ref: str = "M3") -> pd.DataFrame:
    """어르신 단위 짝지은 Wilcoxon 부호순위 검정 — ref 대 각 모델 (충족률 · 최종 검증 통과율)"""
    from scipy.stats import wilcoxon
    out = []
    for metric, table in (("끼니 충족률(%)", per_res.pivot(index="어르신", columns="모델", values="충족률")),
                          ("최종검증 통과율(%)", pd.DataFrame(fc_by_model))):
        if ref not in table:
            continue
        for mdl in table.columns:
            if mdl == ref:
                continue
            pair = table[[ref, mdl]].dropna()
            diff = pair[ref] - pair[mdl]
            try:
                p = float(wilcoxon(pair[ref], pair[mdl], zero_method="zsplit").pvalue) if (diff != 0).any() else 1.0
            except ValueError:
                p = None
            out.append({"지표": metric, "비교": f"{ref} − {mdl}", "어르신 수": len(pair),
                        "기준 모델 중앙값": round(pair[ref].median(), 1), "비교 모델 중앙값": round(pair[mdl].median(), 1),
                        "차이 중앙값": round(diff.median(), 1), "기준 우세 어르신": int((diff > 0).sum()),
                        "기준 열세 어르신": int((diff < 0).sum()), "p (Wilcoxon)": (float(f"{p:.3g}") if p is not None else None)})
    return pd.DataFrame(out)


def main():
    ap = argparse.ArgumentParser(description="개인화 방식 M0~M3 비교")
    ap.add_argument("--days", type=int, default=7, help="앞에서부터 며칠 (기본 7, 최대 28)")
    ap.add_argument("--models", nargs="+", default=["M0", "M1", "M2H", "M2HP", "M2", "M3"])
    ap.add_argument("--k", nargs="+", type=int, default=[2], help="M3 끼니당 1인 대체 한도 (--policy free 일 때, B 실험: 0 1 2)")
    ap.add_argument("--policy", default="target1", choices=["target1", "free"],
                    help="target1 = 당뇨·고혈압·치매 끼니마다 제품 1개 (기본) · free = 필요할 때만")
    ap.add_argument("--order", default="F1,F2,F3", help="사전식 목적 순서")
    ap.add_argument("--eps", type=float, default=0.005, help="F1 허용 오차(상대)")
    ap.add_argument("--eps2", type=float, default=0.01, help="두 번째 목적 허용 오차(상대)")
    ap.add_argument("--allow-zero", action="store_true", help="미배식(0단계) 허용 — 예전 설정과 비교용")
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--evals", type=int, default=22650, help="공통 식단 MOEA/D 평가 횟수")
    ap.add_argument("--budget", type=int, default=None, help="끼니당 식단가 (기본: 시스템 기본값)")
    ap.add_argument("--program", default="default", help="실증 프로그램 설정 (diet/programs: default · gwacheon_2027 · bluefood_2027)")
    ap.add_argument("--out", default=None)
    a = ap.parse_args()
    from diet import program
    program._ACTIVE = program.load(a.program)             # 스크립트는 한 번에 하나라 잠금 없이 지정
    print(f"실증 프로그램: {program.active()['label']} ({program.active()['hash']})")
    order = [s.strip() for s in a.order.split(",")]
    PE.POLICY = a.policy
    SA.FORCE_ONE_FOR_TARGET = (a.policy == "target1")       # 현재 시스템(M2H)도 같은 정책
    if a.policy == "target1":
        a.models = [m for m in a.models if m != "M2"]       # 순차(M2)는 '필요할 때만' 정의라 이 정책에서는 빼고
        a.k = [1]                                           # M3 = 대상 어르신 정확히 1개
    if a.allow_zero:
        SV.SLOT_BOUNDS = {s: (0.0, b[1]) for s, b in SV.SLOT_BOUNDS.items()}

    print("공통 식단·어르신 준비 중 (MOEA/D) …")
    ps, src = load_inputs(a.days, a.seed, a.evals, a.budget)
    ctx = Ctx(ps)
    print(f"  어르신 {len(ctx.patients)}명 · {len(ctx.records)}끼 · 가격 {src} · 제품 {sum(len(x) for x in ctx.products.values())}개")
    summs, dfs, fcs = [], [], {}

    def add(name, fn, extra=0.0):
        t = time.time()
        out = fn()
        plan, st = out if isinstance(out, tuple) else (out, Counter())
        s, d, fr = evaluate(ctx, plan, name, time.time() - t + extra, st)
        summs.append(s); dfs.append(d); fcs[name] = fr
        print(f"  {name:<8} 충족률 {s['끼니 충족률 평균(%)']:>5}% · 조정불가 {s['조정불가 비율(%)']:>5}% · "
              f"안전위반 {s['안전 위반 칸(합계)']}칸(뺀 칸 {s['안전 때문에 뺀 칸(합계)']}) · 최종검증 {s['최종검증 통과율(%)']}% · 1인 하루 {s['1인 하루 비용(원)']:,}원 · 대체 {s['1인 하루 대체 수']}/일 · 폐기 {s['남은 인분(폐기)']}인분 · {s['실행시간(초)']}초")
        return plan

    first = None
    if "M0" in a.models:
        add("M0", lambda: run_m0(ctx))
    if "M1" in a.models or "M2" in a.models:
        first = add("M1", lambda: run_milp(ctx, 0, "m1", order, a.eps, a.eps2))
    m2h = None
    if "M2H" in a.models or "M2HP" in a.models:
        t0 = time.time()
        m2h = run_m2h(ctx)
        t_m2h = time.time() - t0
        if "M2H" in a.models:
            add("M2H", lambda: m2h, extra=t_m2h)
    if "M2HP" in a.models:
        add("M2HP", lambda: run_m2hp(ctx, m2h, a.eps), extra=t_m2h)            # M2H 시간 포함
    if "M2" in a.models:
        add("M2", lambda: run_milp(ctx, 2, "m2", order, a.eps, a.eps2, first=first))
    if "M3" in a.models:
        for k in a.k:
            add("M3" if a.policy == "target1" else f"M3(k={k})", lambda k=k: run_milp(ctx, k, "m3", order, a.eps, a.eps2))
    from diet import pipeline as P
    P.ps_end(ps)

    S = pd.DataFrame(summs)
    print("\n" + S.drop(columns=["MILP 상태", "  자주 어긋난 항목"]).to_string(index=False))
    out = a.out or os.path.join(HERE, "reports", f"개인화비교_{date.today():%Y%m%d}.xlsx")
    os.makedirs(os.path.dirname(out), exist_ok=True)
    D = pd.concat(dfs, ignore_index=True)
    per_res = D.groupby(["모델", "어르신"])[["충족률", "조정불가", "대체수"]].mean().round(3).reset_index()
    per_res["최종검증 통과율"] = [fcs.get(mm, {}).get(pp) for mm, pp in zip(per_res["모델"], per_res["어르신"])]
    T = paired_tests(fcs, per_res, ref="M3") if "M3" in fcs else pd.DataFrame()
    if len(T):
        print("\n[검정] 어르신 단위 짝지은 Wilcoxon (M3 대 각 모델)\n" + T.to_string(index=False))
    with pd.ExcelWriter(out, engine="openpyxl") as xw:
        S.to_excel(xw, sheet_name="모델별_요약", index=False)
        per_res.to_excel(xw, sheet_name="어르신별", index=False)
        if len(T):
            T.to_excel(xw, sheet_name="검정", index=False)
        D.to_excel(xw, sheet_name="끼니별", index=False)
        pd.DataFrame([{"항목": k, "값": str(x)} for k, x in {
            "어르신": "검증 시나리오 합성 어르신 (식별정보 없음)", "일수": a.days, "목적 순서": order,
            "허용 오차": f"F1 {a.eps} · 다음 {a.eps2}", "배식 단계": LEVELS, "제품 가격": "포장 가격 × 1.1 (부가세), 포장 인분 = 제품별 servings_per_pack (모르면 5인분 가정)",
            "남는 인분": f"F3 에서 1인분당 {W_LEFT} (대체 1칸 {W_SUB}) — 그 끼니에 최대한 소진", "가격 출처": src,
            "칸별 최소 배식 단계": {s: b[0] for s, b in SV.SLOT_BOUNDS.items()},
            "풀이": "배식 단계·대체 패턴 완전 열거 + 제품 종류 집합 열거 + 포장 MILP(scipy.optimize.milp = HiGHS) — 정확해",
            "반복 금지": f"대상 어르신 의무 1개 {SA.FORCED_NO_REPEAT_DAYS}일 · 남는 인분 등 일반 {SA.NO_REPEAT_DAYS}일 · 안전 사유 {SA.SAFETY_NO_REPEAT}일 (M2H·M2HP·M3 같은 값)",
            "최종 검증": "당뇨·고혈압 끼니마다 식약처 식단형 식사관리식품 규격 · 그 외 하루마다 KDRI 2025 · 신장질환 제외 (diet/final_check.py)",
            "검정": "어르신 단위 짝지은 Wilcoxon 부호순위 (zero_method=zsplit)",
            "실증 프로그램": f"{program.active()['name']} · {program.active().get('version')} · {program.active()['hash']}"}.items()]).to_excel(xw, sheet_name="조건", index=False)
    print(f"\n저장: {out}")


if __name__ == "__main__":
    main()
