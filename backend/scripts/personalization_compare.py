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

SLOTS = ["밥", "국", "주찬", "부찬1", "부찬2", "김치"]
CAT = {"밥": "밥", "국": "국", "주찬": "주찬", "부찬1": "부찬", "부찬2": "부찬", "김치": "김치"}
LEVELS = list(SV.SERVING_LEVELS)                       # 0, 0.25, 0.5, 0.75, 1, 1.25, 1.5, 2
KEYS = ("energy", "protein", "sodium", "sugar", "sat_fat", "fat", "carb", "fiber", "potassium")
CAPS = ("sodium", "sugar", "sat_fat", "fat")
VAT = 1.1
PACK_DEFAULT = 5
H = 1e4                                                # 반드시 지킬 기준 위반 벌점
W_NUT, W_ENERGY, W_DEM = SV.W_NUT, SV.W_ENERGY, SA.DEMENTIA_W
W_SUB, W_LEFT = 1.0, 2.0                               # F3: 대체 1칸 · 남는 인분 1개
TOL = 1e-3                                             # 기준 판정 허용 (0.1%)
# [2026-12-01] 연구팀 결정: 당뇨·고혈압·치매 어르신은 끼니마다 고령친화식품 1개 (--policy target1, 기본)
#   정확해 모델에서는 '대상 어르신의 패턴 = 제품 1칸'만 허용하고, 맞는 제품이 없으면 P_MISS 벌점과 함께 대체 없이
#   (비대상 어르신은 이미 개봉한 포장의 남는 인분만 1칸까지)
POLICY = "target1"
P_MISS = 1000.0
# 칸별 최소 배식 단계 = serving_agent.SLOT_BOUNDS (미배식 금지: 밥·주찬 0.5, 국·부찬·김치 0.25) — 현재 시스템(M2H)과 같은 값
#   --allow-zero 로 0단계(미배식)를 허용해 비교할 수 있다 (M2H 포함 모든 모델)


def v(x):
    try:
        return float(x or 0)
    except (TypeError, ValueError):
        return 0.0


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


def product_prices(price_scale: float = 1.0, imputed_scale: float = 1.0, pack_assume: int | None = None) -> dict:
    """제품명 → (포장 가격 × 1.1, 포장 인분)
    [2026-12-01] 고령친화우수식품 목록(build_senior_products.py): servings_per_pack 사용.
    가격이 없는 제품(B2B 시설납품가 등)은 같은 칸 제품의 1인분 가격 중앙값 × 포장 인분으로 추정
    민감도 분석(sensitivity_compare.py): price_scale = 모든 제품 가격 배수 · imputed_scale = 추정 가격만 배수 ·
    pack_assume = 내용량을 몰라 포장 인분을 가정한 제품(pack_estimated)의 포장 인분"""
    from statistics import median
    rows = json.load(open(os.path.join(BACKEND, "diet", "data", "products.json"), encoding="utf-8"))
    out, per_serv = {}, {}
    for x in rows:
        serv = int(x.get("servings_per_pack") or 0) or (round(v(x.get("pack_g")) / v(x.get("grams"))) if v(x.get("grams")) and v(x.get("pack_g")) else PACK_DEFAULT)
        serv = max(1, serv)
        if pack_assume and x.get("pack_estimated"):
            serv = int(pack_assume)
        if x.get("pack_price"):
            out[x["name"]] = (round(v(x["pack_price"]) * VAT, 1), serv)
            per_serv.setdefault(x.get("slot"), []).append(v(x["pack_price"]) * VAT / serv)
        else:
            out[x["name"]] = (None, serv)
    med = {k: median(vv) for k, vv in per_serv.items() if vv}
    allm = median([y for vv in per_serv.values() for y in vv]) if per_serv else 0
    for x in rows:
        price, serv = out[x["name"]]
        if price is None:
            out[x["name"]] = (round(med.get(x.get("slot"), allm) * serv * imputed_scale, 1), serv)
    return {k: (round(p_ * price_scale, 1), sv) for k, (p_, sv) in out.items()}


class Ctx:
    """끼니별 기본 칸(식사형태 반영) · 어르신 정보 · 제품"""

    def __init__(self, ps):
        self.ps = ps
        self.pool = ps["pool"]
        self.records = sorted(ps["records"], key=lambda r: (SA._day_no(r["일차"]), {"아침": 0, "점심": 1, "저녁": 2}.get(r["끼니"], 9)))
        self.patients = ps["profiles"]
        self.idx = {(c, m["menu_name"]): m for c, ms in self.pool.items() for m in ms}
        self.mf_over, self.mf_items = ps["mf"]["overrides"], ps["mf"]["items"]
        self.products = SA.load_products()
        self.prices = product_prices()
        en = [p.target_energy for p in self.patients if getattr(p, "target_energy", None)]
        fac = sum(en) / len(en) if en else 700
        self.p0 = {p.name: max(SV._calc_ratio(p, fac), 1e-3) for p in self.patients}
        self.target = {p.name: SA.is_target(p) for p in self.patients}

    def base_items(self, p, r) -> dict:
        over = self.mf_over.get(f"{p.name}||{r['일차']}||{r['끼니']}", {})
        out = {}
        for s in SLOTS:
            nm = r.get(s, "")
            if s in over and over[s] in self.mf_items:
                out[s] = self.mf_items[over[s]]
            elif s == "밥" and str(nm).startswith("-("):
                out[s] = None                                   # 한 그릇 음식: 밥 칸 없음
            else:
                out[s] = self.idx.get((CAT[s], nm))
        return out

    def pack(self, name):
        return self.prices.get(name, (None, PACK_DEFAULT))


# ─────────────────────────── 채점 (모든 모델 공통) ───────────────────────────
def nutrients(items: dict, levels: dict) -> dict:
    return {k: sum(v((items.get(s) or {}).get(k)) * levels.get(s, 0) for s in SLOTS) for k in KEYS}


def criteria(p, n: dict) -> tuple[dict, bool]:
    """→ ({항목: 충족 여부}, 반드시 지킬 기준 모두 충족)"""
    c = p.constraint
    emin, emax = c.energy_min or 500, c.energy_max or 800
    res, hard = {}, True
    res["열량"] = emin * (1 - TOL) <= n["energy"] <= emax * (1 + TOL)
    hard &= res["열량"]
    if c.protein_max or c.protein_min:              # 상한·하한 각각
        res["단백질"] = (n["protein"] <= (c.protein_max or 1e9) * (1 + TOL)) and (n["protein"] >= (c.protein_min or 0) * (1 - TOL))
    if "단백질" in res:
        hard &= res["단백질"]
    for k, ko in zip(CAPS, ("나트륨", "당류", "포화지방", "지방")):
        cap = getattr(c, f"{k}_max", None)
        if cap:
            res[ko] = n[k] <= cap * (1 + TOL)
            hard &= res[ko]
    for k, ko in (("fiber", "식이섬유"), ("potassium", "칼륨"), ("fat", "지방하한")):
        lo = getattr(c, f"{k}_min", None)
        if lo:
            res[ko] = n[k] >= lo * (1 - TOL)
    if c.carb_min or c.carb_max:
        res["탄수화물"] = (n["carb"] >= (c.carb_min or 0) * (1 - TOL)) and (n["carb"] <= (c.carb_max or 1e9) * (1 + TOL))
    return res, hard


def _brain(items, levels) -> bool:
    return any(levels.get(s, 0) > 0 and (items.get(s) or {}) and
               ((items[s].get("brain") if items[s].get("is_product") else SA._brain_tag(items[s])))
               for s in ("국", "주찬", "부찬1", "부찬2"))


def meal_f1(p, items, levels) -> float:
    n = nutrients(items, levels)
    return float(_f1_vec(p, np.array([[n[k] for k in KEYS]]), np.array([_brain(items, levels)]))[0])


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
        rows.append({"어르신": pid, "일차": d, "끼니": m, "충족률": sum(cr.values()) / max(len(cr), 1) * 100,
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
        "최종검증 통과율(%)": round(fc_pass / fc_units * 100, 1) if fc_units else None,
        "  끼니·식약처 규격(당뇨·고혈압)(%)": (fs.get("meal") or {}).get("통과율"),
        "  하루·KDRI(그 외)(%)": (fs.get("day") or {}).get("통과율"),
        "  자주 어긋난 항목": " | ".join(f"{lab}: " + "; ".join(f"{k} {c}" for k, c in list(((fs.get(kd) or {}).get("자주 어긋난 항목") or {}).items())[:3])
                                     for kd, lab in (("meal", "끼니"), ("day", "하루")) if fs.get(kd)),
        "F1 영양 목적 평균": round(df["F1"].mean(), 4),
        "배식 변경 평균(|단계−개인비율|)": round(df["배식변경"].mean(), 3),
        "미배식 칸(1인 하루)": round(df["미배식칸"].sum() / n_res / n_days, 2),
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


# ─────────────────────────── 정확해 (M1 · M2 · M3) ───────────────────────────
#   끼니 하나 × 시설 전체를 '정확히' 푼다 (시간 제한·근사 없음):
#   ① 어르신마다 가능한 모든 배식 조합을 완전 열거 — 칸별 배식 단계(8단계) × 대체 패턴(없음 · 1칸 · 2칸, 제품별)
#      → 패턴(사용 제품 집합)마다 F1 최솟값과, 그 근처(허용 오차 안) 조합의 (F1, F2, F3)
#   ② 끼니당 제품 종류 집합 S(≤ 2종)를 모두 열거 — S 가 정해지면 F1 은 어르신끼리 독립: F1(S) = Σ_i min_{패턴 ⊆ S} F1_i
#   ③ F1 이 최소(허용 오차 안)인 S 마다 포장 MILP — 어르신별 선택지(사용 제품 서명) 중 하나 · 5q ≥ 제공 인분 ·
#      q ≤ '개봉 가능' 인분(대상·안전 사유) · 사전식 F2 → F3 (남는 인분 벌점 포함)  → S 중 가장 좋은 것
def _f1_vec(p, N, brain_ok):
    """N: (n, 9) 영양 합계 → F1 (n,)  — MILP 버전과 같은 식"""
    c = p.constraint
    K = {k: i for i, k in enumerate(KEYS)}
    f = np.zeros(len(N))
    for k in CAPS:
        cap = getattr(c, f"{k}_max", None)
        if cap:
            f += H * np.maximum(0, N[:, K[k]] - cap) / cap
    if c.protein_max:
        f += H * np.maximum(0, N[:, K["protein"]] - c.protein_max) / c.protein_max
    if c.protein_min:
        f += H * np.maximum(0, c.protein_min - N[:, K["protein"]]) / c.protein_min
    emin, emax = c.energy_min or 500, c.energy_max or 800
    E = N[:, K["energy"]]
    f += H * np.maximum(0, emin - E) / emin + H * np.maximum(0, E - emax) / emax
    for q in SV.SOFT_MIN:
        t = getattr(c, f"{q}_min", None)
        if t:
            f += W_NUT * np.maximum(0, t - N[:, K[q]]) / t
    for q in SV.SOFT_MAX:
        t = getattr(c, f"{q}_max", None)
        if t:
            f += W_NUT * np.maximum(0, N[:, K[q]] - t) / t
    etg = SV._target_energy(p)
    f += W_ENERGY * np.abs(E - etg) / etg
    if getattr(p, "dementia", False):
        f += W_DEM * (~brain_ok)
    return f


def _lexi_pick(recs, a, b, eps2):
    """recs 에서 목적 a 최소 → 그 (1+eps2) 안에서 b 최소"""
    m = min(r[a] for r in recs)
    lim = m + eps2 * abs(m) + 1e-6
    return min((r for r in recs if r[a] <= lim), key=lambda r: r[b])


def resident_options(ctx, p, r, k_max, opener_slots, allow_slots, last_used, eps1, forced=False):
    """어르신 1명 · 끼니 1개 → [record]  record = {F1, F2, F3, use: {제품: 개봉가능?}, pick: {칸: (종류, 단계, 메뉴, 제품명)}}"""
    items = ctx.base_items(p, r)
    day = SA._day_no(r["일차"])
    p0 = ctx.p0[p.name]
    free_na = [v(items[s].get("sodium")) for s in SLOTS if items.get(s) and not items[s].get("is_product")
               and v(items[s].get("weight")) > 0]
    na_mean = (sum(free_na) / len(free_na)) if free_na else 0
    base = {}                                        # 칸 → (단계 목록, 영양 (L,9), 비용 (L,), 편차 (L,), 뇌건강 (L,))
    for s in SLOTS:
        m = items.get(s)
        if not m or v(m.get("weight")) <= 0:
            continue
        lv = [1.0] if m.get("is_product") else [l for l in LEVELS if l >= SV.SLOT_BOUNDS[s][0] - 1e-9]
        nut = np.array([[v(m.get(k)) * l for k in KEYS] for l in lv])
        w = (v(m.get("sodium")) / na_mean) if na_mean > 0 and not m.get("is_product") else 1.0
        dev = np.array([0.0 if m.get("is_product") else SV.SPREAD * w * ((l - p0) / p0) ** 2 for l in lv])
        br = np.array([(l > 0 and s in ("국", "주찬", "부찬1", "부찬2") and SA._brain_tag(m)) for l in lv])
        base[s] = (lv, nut, np.array([v(m.get("cost")) * l for l in lv]), dev, br, m)
    def eligible(relax):
        out_ = {}
        for s in SA.REPLACEABLE:
            m = items.get(s)
            if s not in allow_slots or m is None or m.get("one_dish") or s not in base:
                continue
            unsafe = bool(SA.safety_hits(m, p))
            gap = SA.SAFETY_NO_REPEAT if unsafe else (SA.FORCED_NO_REPEAT_DAYS if forced else SA.NO_REPEAT_DAYS)
            if relax:
                gap = 0
            for prod in ctx.products.get(SA.REPLACEABLE[s], []):
                nm = prod["menu_name"]
                if SA.safety_hits(prod, p) or (nm in last_used.get(p.name, {}) and day - last_used[p.name][nm] < gap):
                    continue
                out_.setdefault(s, []).append((nm, prod, s in opener_slots))
        return out_
    prods = eligible(False) if k_max > 0 else {}     # 칸 → [(제품명, 제품, 개봉가능)]
    if forced and not prods and k_max > 0:
        prods = eligible(True)                       # 의무 1개: 반복 금지 때문에 없으면 반복 허용
    patterns = [()]
    ps_ = [(s, x) for s, lst in prods.items() for x in lst]
    if k_max >= 1:
        patterns += [((s, x),) for s, x in ps_]
    if forced:                                       # 대상 어르신: 정확히 1칸 (없음은 벌점)
        pass
    elif k_max >= 2 and opener_slots:                # 개봉할 수 없는 어르신은 남는 인분 1칸만
        for i in range(len(ps_)):
            for j in range(i + 1, len(ps_)):
                (s1, x1), (s2, x2) = ps_[i], ps_[j]
                if s1 != s2 and x1[0] != x2[0]:
                    patterns.append(((s1, x1), (s2, x2)))
    cache = {}

    def grid(fs):                                    # 남은 칸들의 배식 단계 전체 조합 (칸 집합마다 한 번)
        if fs not in cache:
            if fs:
                g = np.stack(np.meshgrid(*[np.arange(len(base[s][0])) for s in fs], indexing="ij"), -1).reshape(-1, len(fs))
                N = sum(base[s][1][g[:, t]] for t, s in enumerate(fs))
                C = sum(base[s][2][g[:, t]] for t, s in enumerate(fs))
                D = sum(base[s][3][g[:, t]] for t, s in enumerate(fs))
                B = np.logical_or.reduce([base[s][4][g[:, t]] for t, s in enumerate(fs)])
            else:
                g, N, C, D, B = np.zeros((1, 0), int), np.zeros((1, len(KEYS))), np.zeros(1), np.zeros(1), np.zeros(1, bool)
            cache[fs] = (g, N, C, D, B)
        return cache[fs]

    out = []
    for pat in patterns:
        fixed = {s: x for s, x in pat}
        fs = tuple(s for s in base if s not in fixed)
        fN = np.zeros(len(KEYS)); fbrain = False
        for s, (nm, prod, _) in fixed.items():
            fN += np.array([v(prod.get(k)) for k in KEYS])
            fbrain |= bool(prod.get("brain"))
        g, N, C, D, B = grid(fs)
        F1 = _f1_vec(p, N + fN, B | fbrain) + (P_MISS if (forced and not pat and ps_) else 0.0)
        m = F1.min()
        keep = np.where(F1 <= m + eps1 * abs(m) + 1e-6)[0]
        for i in keep:
            out.append({"F1": float(F1[i]), "F2": float(C[i]), "F3": float(D[i]) + W_SUB * len(pat),
                        "use": {nm: op for s, (nm, prod, op) in fixed.items()},
                        "fs": fs, "lv": g[i], "fixed": fixed, "base": base})
    return out


def record_pick(x) -> dict:
    """record → {칸: (종류, 단계, 메뉴, 제품명)}"""
    base = x["base"]
    pick = {s: ("base", base[s][0][x["lv"][t]], base[s][5], None) for t, s in enumerate(x["fs"])}
    for s, (nm, prod, _) in x["fixed"].items():
        pick[s] = ("prod", 1.0, prod, nm)
    return pick


def solve_meal(ctx, r, k_max, opener, last_used, order, eps1, eps2):
    """→ ({어르신: record}, 상태)"""
    a, b = order[1], order[2]
    recs = {p.name: resident_options(ctx, p, r, k_max, opener.get(p.name, set()),
                                     set(SA.REPLACEABLE) if k_max else set(), last_used, eps1,
                                     forced=(POLICY == "target1" and k_max > 0 and ctx.target[p.name])) for p in ctx.patients}
    # F1(S): 어르신별 '개봉 가능한' 패턴만 (남는 인분은 F1 단계에서 기대하지 않음 — 보수적)
    best_by_set = {}
    for pid, rs in recs.items():
        d = defaultdict(lambda: np.inf)
        for x in rs:
            if all(x["use"].values()):
                key = frozenset(x["use"])
                d[key] = min(d[key], x["F1"])
        best_by_set[pid] = d
    used = sorted({nm for d in best_by_set.values() for key in d for nm in key})
    lim = SA.MAX_PRODUCTS_PER_MEAL or len(used)
    cands = [frozenset()] + [frozenset([u]) for u in used]
    if lim >= 2:
        cands += [frozenset([u1, u2]) for i, u1 in enumerate(used) for u2 in used[i + 1:]]

    def f1_i(pid, S):
        return min(v_ for key, v_ in best_by_set[pid].items() if key <= S)

    tot = {S: sum(f1_i(pid, S) for pid in recs) for S in cands}
    f1s = min(tot.values())
    C = [S for S in cands if tot[S] <= f1s + eps1 * abs(f1s) + 1e-6]
    best = None
    for S in C:
        opts = {}
        for pid, rs in recs.items():
            tau = f1_i(pid, S)
            tau = tau + eps1 * abs(tau) + 1e-6
            by_sig = defaultdict(list)
            for x in rs:
                if x["F1"] <= tau and set(x["use"]) <= S:
                    by_sig[tuple(sorted(x["use"].items()))].append(x)
            opts[pid] = [_lexi_pick(v_, a, b, eps2) for v_ in by_sig.values()]
        res = _pack_milp(ctx, opts, S, a, b, eps2)
        if res and (best is None or (res[1], res[2]) < (best[1], best[2])):
            best = res
    return best[0], f"S={'+'.join(sorted(best[3])) or '없음'}"


def _pack_milp(ctx, opts, S, a, b, eps2):
    """어르신별 선택지 중 하나 · 포장 정수 q · 사전식 a → b  → (선택, a값, b값, S)"""
    var, lb, ub, integ = [], [], [], []
    rows, rlo, rhi = [], [], []
    for pid, lst in opts.items():
        idx = []
        for x in lst:
            var.append((pid, x)); lb.append(0); ub.append(1); integ.append(1); idx.append(len(var) - 1)
        rows.append({i: 1 for i in idx}); rlo.append(1); rhi.append(1)
    qv = {}
    for nm in sorted(S):
        price, serv = ctx.pack(nm)
        n_all = {i: 1 for i, (pid, x) in enumerate(var) if pid != "q" and nm in x["use"]}
        n_open = {i: 1 for i, (pid, x) in enumerate(var) if pid != "q" and x["use"].get(nm)}
        q = len(var); var.append(("q", nm)); lb.append(0); ub.append(math.ceil(len(n_all) / serv) + 1); integ.append(1)
        qv[nm] = (q, price or 0, serv, n_all)
        rows.append({**{i: -1 for i in n_all}, q: serv}); rlo.append(0); rhi.append(np.inf)      # 5q ≥ 제공
        rows.append({q: 1, **{i: -1 for i in n_open}}); rlo.append(-np.inf); rhi.append(0)       # 대상이 있을 때만 개봉
    n = len(var)

    def obj(name):
        c = np.zeros(n)
        for i, x in enumerate(var):
            if x[0] != "q":
                c[i] = x[1][name]
        for nm, (q, price, serv, n_all) in qv.items():
            if name == "F2":
                c[q] += price
            if name == "F3":
                c[q] += W_LEFT * serv
                for i in n_all:
                    c[i] -= W_LEFT
        return c

    def solve(c, extra):
        R = list(rows) + [e[0] for e in extra]
        data, ri, ci = [], [], []
        for k_, co in enumerate(R):
            for j, val in co.items():
                ri.append(k_); ci.append(j); data.append(val)
        A = csr_matrix((data, (ri, ci)), shape=(len(R), n))
        res = milp(c, integrality=np.array(integ), bounds=Bounds(lb, ub),
                   constraints=[LinearConstraint(A, list(rlo) + [e[1] for e in extra], list(rhi) + [e[2] for e in extra])],
                   options={"disp": False, "mip_rel_gap": 1e-9})
        return res.x
    ca = obj(a)
    x = solve(ca, [])
    if x is None:
        return None
    va = float(ca @ x)
    cb = obj(b)
    x2 = solve(cb, [({j: ca[j] for j in range(n) if ca[j]}, -np.inf, va + eps2 * abs(va) + 1e-6)])
    x = x2 if x2 is not None else x
    pick = {}
    for i, (pid, rec) in enumerate(var):
        if pid != "q" and x[i] > 0.5:
            pick[pid] = rec
    return pick, float(ca @ x), float(cb @ x), S


def run_milp(ctx: Ctx, k_max: int, mode: str, order, eps1, eps2, time_limit=None, first: dict | None = None):
    """mode: 'm1'(대체 없음) · 'm3'(동시) · 'm2'(first = M1 결과에서 못 맞춘 대상만 개봉)"""
    if order[0] != "F1":
        raise SystemExit("목적 순서는 F1 으로 시작해야 합니다 (예: F1,F2,F3 또는 F1,F3,F2)")
    plan, status, last_used = {}, Counter(), defaultdict(dict)
    k = 0 if mode == "m1" else k_max
    for r in ctx.records:
        opener = {}
        for p in ctx.patients:
            items = ctx.base_items(p, r)
            unsafe = {s for s in SA.REPLACEABLE if items.get(s) and SA.safety_hits(items[s], p)}
            need = ctx.target[p.name]
            if mode == "m2":                       # M1 결과로도 기준을 못 맞춘 대상 어르신만 개봉 가능
                x = first[(p.name, r["일차"], r["끼니"])]
                need = need and not criteria(p, nutrients(x["items"], x["levels"]))[1]
            opener[p.name] = set(SA.REPLACEABLE) if need else unsafe
        picks, st = solve_meal(ctx, r, k, opener, last_used, order, eps1, eps2)
        status[st if k else "제품 없음"] += 1
        day = SA._day_no(r["일차"])
        for p in ctx.patients:
            items = ctx.base_items(p, r)
            levels = {s: 0.0 for s in SLOTS}
            subs = []
            for s, (kind, l, m, nm) in record_pick(picks[p.name]).items():
                if kind == "prod":
                    items[s] = m
                    subs.append((s, nm))
                    last_used[p.name][nm] = day
                levels[s] = l
            plan[(p.name, r["일차"], r["끼니"])] = {"items": items, "levels": levels, "subs": subs}
    return plan, status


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
    ap.add_argument("--out", default=None)
    a = ap.parse_args()
    order = [s.strip() for s in a.order.split(",")]
    global POLICY
    POLICY = a.policy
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
              f"최종검증 {s['최종검증 통과율(%)']}% · 1인 하루 {s['1인 하루 비용(원)']:,}원 · 대체 {s['1인 하루 대체 수']}/일 · 폐기 {s['남은 인분(폐기)']}인분 · {s['실행시간(초)']}초")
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
            "검정": "어르신 단위 짝지은 Wilcoxon 부호순위 (zero_method=zsplit)"}.items()]).to_excel(xw, sheet_name="조건", index=False)
    print(f"\n저장: {out}")


if __name__ == "__main__":
    main()
