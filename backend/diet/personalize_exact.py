# -*- coding: utf-8 -*-
"""[2026-12-01] 개인화 정확해 (M3) — 배식량 · 대체찬 · 포장을 끼니마다 시설 전체에 대해 한 번에 결정

  Care-Eat 개인화 단계의 기본 방식. (기존 방식 = substitute_agent 탐욕 교체 → serving_agent 이산 국소탐색)
  풀이: 어르신마다 배식 단계 × 대체 패턴 완전 열거 → 끼니당 제품 종류 집합 S(≤2종) 열거 → 포장 MILP(HiGHS)
        사전식 목적 F1(영양 적합) → F2(총비용: 메뉴 재료비 + 포장 가격 × 1.1) → F3(메뉴 유지 + 남는 인분 소진)
  정책: 당뇨·고혈압·치매 어르신은 끼니마다 고령친화식품 정확히 1개 (연구팀 결정 2026-12-01)
        개봉 포장의 남는 인분은 같은 끼니의 다른 어르신에게 (피할 식재료 없을 때)
        같은 제품 반복 금지: 의무 1개 3일 · 일반 14일 · 안전 사유 3일 (substitute_agent 와 같은 값)
  검증: scripts/personalization_compare.py (M0~M3 비교 · 최종 검증 · Wilcoxon) · sensitivity_compare.py · scale_compare.py
        — 논문 실험과 운영이 이 모듈의 같은 코드를 쓴다

  운영 연결 (pipeline.ps_personalize)
    personalize(ps) → ps 에 sub(대체찬 기록·안전 확인 목록) · personal(개인 메뉴) · sub_products · serving_pre(칸별 배식 단계)
    serving_agent 는 serving_pre 가 있으면 배식량 탐색을 건너뛰고 그 단계로 배식표·예상 영양·표시를 만든다
    실패하면(예외) pipeline 이 기존 방식으로 자동 대체 — 환경변수 DIET_PERSONALIZE=heuristic 이면 처음부터 기존 방식
"""
from __future__ import annotations

import json
import math
import os
import time
from collections import Counter, defaultdict

import numpy as np
from scipy.optimize import Bounds, LinearConstraint, milp
from scipy.sparse import csr_matrix

from . import serving_agent as SV
from . import substitute_agent as SA

BACKEND = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MODE = os.getenv("DIET_PERSONALIZE", "exact").lower()          # exact | heuristic
MILP_TIME_LIMIT = float(os.getenv("DIET_MILP_TIME_LIMIT", "60"))   # 포장 MILP 1회 시간 제한(초) — 넘으면 그때까지의 최선해
EPS1, EPS2 = 0.005, 0.01                                        # F1 · 두 번째 목적 허용 오차(상대)
ORDER = ("F1", "F2", "F3")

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
# [2026-12-01] 안전 (알레르기 · 약물-음식 상호작용) — 목적의 맨 앞 단계, 점수가 아니라 규칙
#   · 피할 식재료가 든 칸은 어떤 경우에도 그대로 주지 않는다 (밥·김치 포함 모든 칸)
#   · 국·주찬·부찬은 안전한 제품으로 바꾼다 (최대 2칸 — 대상 어르신도 안전 사유면 2칸). 반복 금지 때문에 없으면 반복 허용
#   · 바꿀 제품이 없거나 밥·김치면 그 칸을 빼고(미배식 금지의 예외) 영양사 확인 목록에 올린다
#   사전식 순서: SAFE(바꿀 수 있었는데 뺀 칸 수) → F1 영양 → F2 비용 → F3 현장 부담
#   약물-영양성분 규칙(예: 칼륨 상한)은 개인 기준(constraint)으로 들어오면 F1 의 '반드시 지킬 기준'으로 처리된다
MAX_SAFETY_SUBS = 2
# [2026-12-01] 안전 교체 칸 → 제품 분류. 김치는 안전 사유일 때만 부찬 제품으로, 한 그릇 음식(주찬)도 안전 사유면 주찬 제품으로
#   밥이 걸리면 쌀밥으로 바꾸고(죽식 어르신은 제외 — 칸을 뺌), 한 그릇 음식을 제품으로 바꾸면 쌀밥을 함께 준다
SAFETY_SLOT_CAT = {"국": "국", "주찬": "주찬", "부찬1": "부찬", "부찬2": "부찬", "김치": "부찬"}
PLAIN_RICE = "쌀밥"
# 칸별 최소 배식 단계 = serving_agent.SLOT_BOUNDS (미배식 금지: 밥·주찬 0.5, 국·부찬·김치 0.25) — 현재 시스템(M2H)과 같은 값
#   --allow-zero 로 0단계(미배식)를 허용해 비교할 수 있다 (M2H 포함 모든 모델)


def v(x):
    try:
        return float(x or 0)
    except (TypeError, ValueError):
        return 0.0


def product_prices(price_scale: float = 1.0, imputed_scale: float = 1.0, pack_assume: int | None = None) -> dict:
    """제품명 → (포장 가격 × 1.1, 포장 인분)
    [2026-12-01] 고령친화우수식품 목록(build_senior_products.py): servings_per_pack 사용.
    가격이 없는 제품(B2B 시설납품가 등)은 같은 칸 제품의 1인분 가격 중앙값 × 포장 인분으로 추정
    민감도 분석(sensitivity_compare.py): price_scale = 모든 제품 가격 배수 · imputed_scale = 추정 가격만 배수 ·
    pack_assume = 내용량을 몰라 포장 인분을 가정한 제품(pack_estimated)의 포장 인분"""
    from statistics import median
    from . import program
    rows = json.load(open(program.products_path(), encoding="utf-8"))       # [12/3] 실증 프로그램별 제품 표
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
        from . import program
        self.products = SA.load_products(program.products_path())
        self.prices = product_prices()
        en = [p.target_energy for p in self.patients if getattr(p, "target_energy", None)]
        fac = sum(en) / len(en) if en else 700
        self.p0 = {p.name: max(SV._calc_ratio(p, fac), 1e-3) for p in self.patients}
        self.target = {p.name: program.is_sub_person(p) for p in self.patients}      # 대체찬을 받는 어르신(끼니 무관)
        self.ptype = {p.name: program.resident_type(p) for p in self.patients}

    def extra_ok(self, p, meal) -> bool:
        """남는 인분(개봉 포장)을 받을 수 있나 — 기존 정책은 누구나, 실증 프로그램은 그 끼니에 대체찬을 받는 유형만
        (예: 과천 당뇨(A)는 대체찬 없음 → 남는 인분도 주지 않음). 안전 교체는 따로 항상 허용"""
        from . import program
        if not isinstance(program.active().get("substitution"), dict):
            return True
        return program.is_sub_meal(p, meal)

    def is_sub(self, p, meal) -> bool:
        """[12/3] 이 끼니에 의무 대체찬 1개 — 실증 프로그램 설정(유형별 끼니) · 기본 = 당뇨·고혈압·치매 끼니마다"""
        from . import program
        return program.is_sub_meal(p, meal)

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

    def plain_rice(self, p):
        """안전 교체용 쌀밥 (피할 식재료 없을 때)"""
        m = self.idx.get(("밥", PLAIN_RICE))
        return m if m and not SA.safety_hits(m, p) else None

    def pack(self, name):
        return self.prices.get(name, (None, PACK_DEFAULT))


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
        hi = getattr(c, f"{k}_max", None) if k != "fat" else None      # [12/4] V2 ±10% 상한
        if hi:
            res[ko] = res.get(ko, True) and n[k] <= hi * (1 + TOL)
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
    for q in tuple(SV.SOFT_MAX) + ("fiber", "potassium"):     # [12/4] V2 식이섬유·칼륨 ±10% 상한 (권장 기준)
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


def _levels() -> list:
    """[12/4] 배식 단계 — 프로그램 설정 portion_levels 가 있으면 그 값 (블루푸드 V2: 0.5~1.5배, 0.25 단위)"""
    try:
        from .program import active
        pl = active().get("portion_levels")
        return [float(x) for x in pl] if pl else LEVELS
    except Exception:
        return LEVELS


def _base_entry(m, s, p0, na_mean):
    lv = [1.0] if m.get("is_product") else [l for l in _levels() if l >= SV.SLOT_BOUNDS[s][0] - 1e-9]
    nut = np.array([[v(m.get(k)) * l for k in KEYS] for l in lv])
    w = (v(m.get("sodium")) / na_mean) if na_mean > 0 and not m.get("is_product") else 1.0
    dev = np.array([0.0 if m.get("is_product") else SV.SPREAD * w * ((l - p0) / p0) ** 2 for l in lv])
    br = np.array([(l > 0 and s in ("국", "주찬", "부찬1", "부찬2") and SA._brain_tag(m)) for l in lv])
    return (lv, nut, np.array([v(m.get("cost")) * l for l in lv]), dev, br, m)


def resident_options(ctx, p, r, k_max, opener_slots, allow_slots, last_used, eps1, forced=False, extra_ok=True):
    """어르신 1명 · 끼니 1개 → [record]  record = {F1, F2, F3, use: {제품: 개봉가능?}, pick: {칸: (종류, 단계, 메뉴, 제품명)}}"""
    items = ctx.base_items(p, r)
    day = SA._day_no(r["일차"])
    p0 = ctx.p0[p.name]
    free_na = [v(items[s].get("sodium")) for s in SLOTS if items.get(s) and not items[s].get("is_product")
               and v(items[s].get("weight")) > 0]
    na_mean = (sum(free_na) / len(free_na)) if free_na else 0
    base = {}                                        # 칸 → (단계 목록, 영양 (L,9), 비용 (L,), 편차 (L,), 뇌건강 (L,), 메뉴)
    for s in SLOTS:
        m = items.get(s)
        if not m or v(m.get("weight")) <= 0:
            continue
        base[s] = _base_entry(m, s, p0, na_mean)
    # 안전: 피할 식재료가 든 칸 (모든 칸)
    unsafe_all = {s for s in base if SA.safety_hits(base[s][5], p)} if getattr(p, "avoid", None) else set()
    if unsafe_all and getattr(p, "meal_texture_rice", "") != "죽":
        rice = ctx.plain_rice(p)
        one_dish_bad = any((base[s][5] or {}).get("one_dish") for s in unsafe_all)
        if rice is not None and ("밥" in unsafe_all or ("밥" not in base and one_dish_bad)):
            base["밥"] = _base_entry(rice, "밥", p0, na_mean)      # 밥 → 쌀밥 (한 그릇 음식을 바꿀 때도 밥을 함께)
            unsafe_all.discard("밥")

    def eligible(relax):
        out_ = {}
        for s, cat_ in SAFETY_SLOT_CAT.items():
            m = items.get(s)
            if m is None or s not in base:
                continue
            unsafe = s in unsafe_all
            if not unsafe and (s not in allow_slots or s not in SA.REPLACEABLE or m.get("one_dish")):
                continue                             # 김치·한 그릇 음식은 안전 사유일 때만 바꾼다
            gap = SA.SAFETY_NO_REPEAT if unsafe else (SA.FORCED_NO_REPEAT_DAYS if forced else SA.NO_REPEAT_DAYS)
            if relax:
                gap = 0
            from . import program as _pg
            for prod in _pg.filter_products(p, ctx.products.get(cat_, [])):     # [12/3] 유형별 제품 기준
                nm = prod["menu_name"]
                if SA.safety_hits(prod, p) or (nm in last_used.get(p.name, {}) and day - last_used[p.name][nm] < gap):
                    continue
                out_.setdefault(s, []).append((nm, prod, s in opener_slots or unsafe))
        return out_
    prods = eligible(False) if k_max > 0 else {}     # 칸 → [(제품명, 제품, 개봉가능)]
    if k_max > 0 and unsafe_all:
        relaxed = None
        for s in unsafe_all & set(SAFETY_SLOT_CAT):
            if not prods.get(s):
                relaxed = relaxed or eligible(True)
                if relaxed.get(s):
                    prods[s] = relaxed[s]               # 안전 교체: 반복 금지 때문에 없으면 반복 허용
    if forced and not prods and k_max > 0:
        prods = eligible(True)                       # 의무 1개: 반복 금지 때문에 없으면 반복 허용
    cover = sorted(s for s in unsafe_all if prods.get(s))          # 바꿔야 하고 바꿀 수 있는 칸
    need = min(len(cover), MAX_SAFETY_SUBS)
    ps_ = [(s, x) for s, lst in prods.items() for x in lst]
    patterns = [()]
    if cover:                                        # 안전 교체가 필요한 끼니: 문제 칸에만 제품 (못 바꾼 칸은 빼고 SAFE 로 셈)
        cs = [(s, x) for s, x in ps_ if s in cover]
        patterns += [((s, x),) for s, x in cs]
        if need >= 2:
            for i in range(len(cs)):
                for j in range(i + 1, len(cs)):
                    (s1, x1), (s2, x2) = cs[i], cs[j]
                    if s1 != s2 and x1[0] != x2[0]:
                        patterns.append(((s1, x1), (s2, x2)))
    else:
        if k_max >= 1 and (forced or extra_ok):         # extra_ok=False: 이 끼니엔 대체찬을 안 받는 어르신(남는 인분도 주지 않음)
            patterns += [((s, x),) for s, x in ps_]
        if not forced and k_max >= 2 and opener_slots:   # (free 정책) 개봉할 수 없는 어르신은 남는 인분 1칸만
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
        fs = tuple(s for s in base if s not in fixed and s not in unsafe_all)     # 피할 식재료 칸은 배식하지 않음
        fN = np.zeros(len(KEYS)); fbrain = False
        for s, (nm, prod, _) in fixed.items():
            fN += np.array([v(prod.get(k)) for k in KEYS])
            fbrain |= bool(prod.get("brain"))
        g, N, C, D, B = grid(fs)
        F1 = _f1_vec(p, N + fN, B | fbrain) + (P_MISS if (forced and not pat and ps_) else 0.0)
        safe = need - len(fixed) if cover else 0
        m = F1.min()
        keep = np.where(F1 <= m + eps1 * abs(m) + 1e-6)[0]
        for i in keep:
            out.append({"SAFE": safe, "skey": frozenset() if cover else frozenset(x_[0] for x_ in fixed.values()),
                        "F1": float(F1[i]), "F2": float(C[i]), "F3": float(D[i]) + W_SUB * len(pat),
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
                                     forced=(POLICY == "target1" and k_max > 0 and ctx.is_sub(p, r["끼니"])),
                                     extra_ok=ctx.extra_ok(p, r["끼니"])) for p in ctx.patients}
    # F1(S): 어르신별 '개봉 가능한' 패턴만 (남는 인분은 F1 단계에서 기대하지 않음 — 보수적)
    best_by_set = {}
    for pid, rs in recs.items():
        d = defaultdict(lambda: (np.inf, np.inf))
        for x in rs:
            if all(x["use"].values()):
                key = x["skey"]                       # 안전 교체 제품은 끼니당 2종 제한에서 제외 (substitute_agent 와 같은 규칙)
                d[key] = min(d[key], (x["SAFE"], x["F1"]))
        best_by_set[pid] = d
    used = sorted({nm for d in best_by_set.values() for key in d for nm in key})
    lim = SA.MAX_PRODUCTS_PER_MEAL or len(used)
    cands = [frozenset()] + [frozenset([u]) for u in used]
    if lim >= 2:
        cands += [frozenset([u1, u2]) for i, u1 in enumerate(used) for u2 in used[i + 1:]]

    def f1_i(pid, S):
        return min(v_ for key, v_ in best_by_set[pid].items() if key <= S)

    tot = {}
    for S in cands:                                   # (안전: 뺀 칸 수 합, 영양 F1 합) — 안전 먼저
        t = [f1_i(pid, S) for pid in recs]
        tot[S] = (sum(x[0] for x in t), sum(x[1] for x in t))
    s_min = min(t[0] for t in tot.values())
    f1s = min(t[1] for t in tot.values() if t[0] == s_min)
    C = [S for S in cands if tot[S][0] == s_min and tot[S][1] <= f1s + eps1 * abs(f1s) + 1e-6]
    best = None
    for S in C:
        opts = {}
        for pid, rs in recs.items():
            sf, tau = f1_i(pid, S)
            tau = tau + eps1 * abs(tau) + 1e-6
            by_sig = defaultdict(list)
            for x in rs:
                if x["SAFE"] == sf and x["F1"] <= tau and x["skey"] <= S:
                    by_sig[tuple(sorted(x["use"].items()))].append(x)
            opts[pid] = [_lexi_pick(v_, a, b, eps2) for v_ in by_sig.values()]
        res = _pack_milp(ctx, opts, S, a, b, eps2)
        if res and (best is None or (res[1], res[2]) < (best[1], best[2])):
            best = res
    if best is None:                                 # MILP 이 해를 못 낸 경우(시간 제한 등) — 대체 없이 배식량만 (F1 최소)
        pick = {}
        for pid, rs in recs.items():
            plain = [x for x in rs if not x["use"]] or rs
            pick[pid] = min(plain, key=lambda x: (x["SAFE"], x["F1"], x[a], x[b]))
        return pick, "대체 없음(MILP 해 없음)"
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
    for nm in sorted(set(S) | {nm_ for lst in opts.values() for x in lst for nm_ in x["use"]}):   # + 안전 교체 제품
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
                   options={"disp": False, "mip_rel_gap": 1e-9, "time_limit": MILP_TIME_LIMIT})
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


def run_milp(ctx: Ctx, k_max: int, mode: str, order, eps1, eps2, time_limit=None, first: dict | None = None, progress=None):
    """mode: 'm1'(대체 없음) · 'm3'(동시) · 'm2'(first = M1 결과에서 못 맞춘 대상만 개봉)"""
    if order[0] != "F1":
        raise SystemExit("목적 순서는 F1 으로 시작해야 합니다 (예: F1,F2,F3 또는 F1,F3,F2)")
    plan, status, last_used = {}, Counter(), defaultdict(dict)
    k = 0 if mode == "m1" else k_max
    for i_r, r in enumerate(ctx.records):
        if progress:
            progress(i_r, len(ctx.records))
        opener = {}
        for p in ctx.patients:
            items = ctx.base_items(p, r)
            unsafe = {s for s in SAFETY_SLOT_CAT if items.get(s) and SA.safety_hits(items[s], p)}
            need = ctx.is_sub(p, r["끼니"])
            if mode == "m2":                       # M1 결과로도 기준을 못 맞춘 대상 어르신만 개봉 가능
                x = first[(p.name, r["일차"], r["끼니"])]
                need = need and not criteria(p, nutrients(x["items"], x["levels"]))[1]
            opener[p.name] = (set(SA.REPLACEABLE) | unsafe) if need else unsafe
        picks, st = solve_meal(ctx, r, k, opener, last_used, order, eps1, eps2)
        status[st if k else "제품 없음"] += 1
        day = SA._day_no(r["일차"])
        for p in ctx.patients:
            items = ctx.base_items(p, r)
            levels = {s: 0.0 for s in SLOTS}
            subs = []
            for s, (kind, l, m, nm) in record_pick(picks[p.name]).items():
                if kind == "prod":
                    subs.append((s, nm))
                    last_used[p.name][nm] = day
                items[s] = m                               # 밥 → 쌀밥 같은 안전 교체도 반영
                levels[s] = l
            plan[(p.name, r["일차"], r["끼니"])] = {"items": items, "levels": levels, "subs": subs}
    return plan, status



# ─────────────────────────── 운영 연결 ───────────────────────────
def _items_list(ctx, p, r, chosen: dict | None = None) -> list:
    """substitute_agent 와 같은 6칸 목록 (대체 사유 판정용) — chosen: {칸: 메뉴} 로 덮어씀"""
    no_rice = {"menu_name": SA.ONE_DISH_RICE_LABEL, **{k: 0 for k in SA.NUT_KEYS}, "texture": "적합"}
    base = ctx.base_items(p, r)
    out = []
    for s in SLOTS:
        m = (chosen or {}).get(s) or base.get(s)
        out.append(m if m else (no_rice if s == "밥" else {"menu_name": r.get(s, ""), **{k: 0 for k in SA.NUT_KEYS}}))
    return out


def _sub_records(ctx, plan: dict, base_std) -> tuple[list, list]:
    """정확해 결과 → substitute_agent 와 같은 형식의 (대체 기록, 안전 확인 목록) — 화면·발주·요약이 그대로 쓰도록"""
    pool_index = {(c, m["menu_name"]): m for c, ms in ctx.pool.items() for m in ms}
    subs, flags = [], []
    rec = {(r["일차"], r["끼니"]): r for r in ctx.records}
    pat = {p.name: p for p in ctx.patients}
    for (pid, d, m), x in plan.items():
        p, r = pat[pid], rec[(d, m)]
        target = ctx.is_sub(p, m)
        ratio = ctx.p0[pid]
        if x["subs"]:
            before = _items_list(ctx, p, r)
            after = _items_list(ctx, p, r, {s: x["items"][s] for s, _ in x["subs"]})
            v0, why0 = SA._violation(before, p, base_std, ratio, {}, not target)
            v1, why1 = SA._violation(after, p, base_std, ratio, {}, not target)
            reason = SA._reason_label(why0)
            if target:
                reason = reason or f"유형 맞춤 고령친화식품 ({ctx.ptype[pid]['label']})"
            else:
                hits = sorted({h for s, _ in x["subs"] for h in SA.safety_hits(before[SLOTS.index(s)], p)})
                reason = (reason or f"안전(피할 식재료): {'·'.join(hits)}") if hits else "개봉 포장 남는 인분 소진"
            meal_before, meal_after = SA._meal_nut(before, ratio), SA._meal_nut(after, ratio)
            for s, nm in x["subs"]:
                prod, orig = x["items"][s], before[SLOTS.index(s)]
                subs.append({
                    "name": pid, "type": p.disease_type_label + ("·치매" if getattr(p, "dementia", False) else ""),
                    "texture": f"{p.meal_texture_rice}/{p.meal_texture_side}",
                    "day": d, "meal": m, "slot": s, "orig": orig.get("menu_name"),
                    "product": nm, "maker": prod.get("maker"), "stage": prod.get("stage"),
                    "cook": prod.get("cook") or SA.COOK_BY_TEXTURE.get(p.meal_texture_side, "그대로"), "grams": prod.get("weight"),
                    "reason": reason,
                    "resolved": [k_ for k_ in dict.fromkeys(SA._why_key(w) for w in why0)
                                 if k_ not in {SA._why_key(w) for w in why1}],
                    "priority_w": max([SA._w(p, SA._why_key(w)) for w in why0 if SA._why_key(w) != "safety"] or [None],
                                      key=lambda z: z or 0),
                    "v_before": round(v0, 3), "v_after": round(v1, 3),
                    "nut": {"ratio": round(ratio, 2), "limits": SA._limits(p, base_std), "meal_before": meal_before,
                            "orig": SA._item_nut(orig), "product": SA._item_nut(prod), "meal_after": meal_after},
                    "method": "정확해(M3)",
                })
        if getattr(p, "avoid", None):                 # 안전 문제로 뺀 칸(바꿀 제품 없음·밥·김치) → 영양사 확인 목록 (기존과 같은 형식)
            b0 = ctx.base_items(p, r)
            for s in SLOTS:
                mm = x["items"].get(s)
                if mm is not None and b0.get(s) is not mm and not mm.get("is_product"):     # 밥 → 쌀밥 안전 교체
                    orig = b0.get(s) or {}
                    flags.append({"elderly_id": pid, "day": d, "meal": m, "slot": s,
                                  "menu": orig.get("menu_name") or "(한 그릇 음식)",
                                  "reason": ("·".join(sorted(set(SA.safety_hits(orig, p)))) if orig else "한 그릇 음식 대체")
                                  + f" — {mm.get('menu_name')}(으)로 바꿈", "omitted": False, "replaced_with": mm.get("menu_name"),
                                  "alternatives": []})
                    continue
                if not mm or (mm.get("is_product") and any(s == s_ for s_, _ in x["subs"])):
                    continue
                h = SA.safety_hits(mm, p)
                if h:
                    served = x["levels"].get(s, 0) > 0
                    flags.append({"elderly_id": pid, "day": d, "meal": m, "slot": s, "menu": mm.get("menu_name"),
                                  "reason": "·".join(sorted(set(h))) + (" — 제공함(확인 필요)" if served else " — 이 칸 빼고 배식(대체 제품 없음)"),
                                  "omitted": not served,
                                  "alternatives": SA.safe_alternatives(mm, CAT[s], p, pool_index)})
    return subs, flags


def personalize(ps: dict, progress=None) -> dict:
    """ps(meal_form 까지 마친 상태) → 정확해로 대체찬·배식 단계 결정 → pipeline 이 쓰는 형식으로"""
    from . import registry
    t0 = time.time()
    ctx = Ctx(ps)
    cb = (lambda i, n: progress(f"개인화(정확해) {i}/{n}끼")) if progress else None
    plan, status = run_milp(ctx, 1, "m3", list(ORDER), EPS1, EPS2, progress=cb)
    base_std = registry.get(ps["state"]["constraint_key"]) if registry.has(ps["state"]["constraint_key"]) else None
    subs, flags = _sub_records(ctx, plan, base_std)
    mf = ps["mf"]
    personal = {k: dict(v_) for k, v_ in mf["overrides"].items()}
    pat = {p.name: p for p in ctx.patients}
    rec = {(r["일차"], r["끼니"]): r for r in ctx.records}
    pre = {}
    for (pid, d, m), x in plan.items():
        k = f"{pid}||{d}||{m}"
        if x["subs"]:
            personal.setdefault(k, {}).update({s: nm for s, nm in x["subs"]})
        b0 = ctx.base_items(pat[pid], rec[(d, m)])
        for s in SLOTS:                               # 밥 → 쌀밥 같은 안전 교체(제품 아님)
            mm = x["items"].get(s)
            if mm is not None and b0.get(s) is not mm and not mm.get("is_product"):
                personal.setdefault(k, {})[s] = mm["menu_name"]
        hard = criteria(next(p for p in ctx.patients if p.name == pid), nutrients(x["items"], x["levels"]))[1]
        only_prod = all((x["items"].get(s) or {}).get("is_product") or x["levels"].get(s, 0) == 0 for s in SLOTS)
        pre[k] = ({s: float(x["levels"].get(s, 0.0)) for s in SLOTS},
                  "제품만" if only_prod else ("조정완료" if hard else "조정불가(기준 일부 초과)"))
    sub_products = {**{pr["menu_name"]: pr for lst in ctx.products.values() for pr in lst}, **mf["items"]}
    n_people = len({s["name"] for s in subs})
    msg = (f"[개인화·정확해] 대체 {len(subs)}건 ({n_people}명) · {len(ctx.records)}끼 · {time.time() - t0:.0f}초"
           + (f" · MILP 해 없음 {sum(c for k_, c in status.items() if '해 없음' in k_)}끼" if any('해 없음' in k_ for k_ in status) else ""))
    print(msg)
    sub = {"personal_menus": {k: dict(v_) for k, v_ in personal.items()}, "substitutions": subs,
           "sub_products": sub_products, "safety_flags": flags, "messages": [msg], "method": "exact"}
    return {**ps, "sub": sub, "personal": personal, "sub_products": sub_products, "serving_pre": pre,
            "personalizer": {"method": "exact", "seconds": round(time.time() - t0, 1), "note": msg}}
