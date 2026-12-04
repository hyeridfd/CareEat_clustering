# -*- coding: utf-8 -*-
"""[2026-12-04] 실증 프로그램 영양 기준 V2 — 연구팀 「영양성분 기준치 V2」 표를 그대로 옮긴 것

설정: diet/programs/<프로그램>.json 의 "nutrition" (없으면 예전 방식: KDRI 공통 + 질환 지침 + 식약처 규격)

  common   공통 식단(1단계 MOEA/D) 끼니 기준        과천 = 당뇨 기준 · 블루푸드 = C1 영양 양호형
  energy   개인 목표 열량                           weight = 체중 × kcal/kg − 간식 ÷ 3 (과천) · eer = KDRI 에너지필요추정량 (블루푸드)
  base     모든 어르신 개인 기준 (= 기준 식단 열)
  cluster  유형별 덧씌움 (블루푸드 C2·C3)
  disease  동반 질환 덧씌움 (diabetes · hypertension · dementia)
  micro    치매 미량영양소 (하루 기준) — 메뉴 DB 에 성분이 없어 지금은 목표만 기록 (최적화·판정 대상 아님)

결합 규칙 (V2 L열) = 같은 영양소는 더 엄격한 값: 하한은 높은 값 · 상한은 낮은 값 · 범위는 겹치는 구간
  → agents/manager.resolve_constraints 가 그대로 처리

규칙 한 줄: {"n": 영양소, "b": "min"|"max", 아래 중 하나, "src": 근거}
  "pctE": 0.10                     끼니 열량의 비율 (목표 열량으로 g 환산)
  "v": 18                          끼니 절대값
  "v": {"male": 10, "female": 8}   성별 · {"65_74": 633, "75": 600} 나이 · {"male_75": 7, ...} 성별+나이
  "per_kg": 1.2, "floor": {...}    체중(BMI 25 이상은 조정체중) × g/kg/일 ÷ 3, floor 보다 낮으면 floor
  "pm": 0.10                       값 ±10% 범위 (하한·상한 둘 다 — 권장·충분섭취량, 연구팀 2026-12-04)
  "k_guard": true                  칼륨 보강 제외 조건(신장질환 · eGFR 45 미만 · 칼륨 보존 이뇨제 · ACE 억제제 · ARB)이면 적용 안 함
"""
from __future__ import annotations

import re

KCAL = {"sugar": 4, "carb": 4, "protein": 4, "fat": 9, "sat_fat": 9}
SOFT = {("fiber", "min"), ("fiber", "max"), ("potassium", "min"), ("potassium", "max"), ("fat", "min"), ("carb", "min"), ("carb", "max")}   # M3 권장 기준 (나머지는 반드시 지킬 기준)
DISEASE_AGENT = {"diabetes": "diabetes", "hypertension": "hypertension", "dementia": "cognition"}
K_GUARD_RE = re.compile(r"(프릴|pril|사르탄|sartan|스피로노락톤|spironolactone|아밀로라이드|amiloride|트리암테렌|triamterene|"
                        r"에플레레논|eplerenone|ACE\s*억제|안지오텐신|\bARB\b|칼륨\s*보존)", re.I)


def cfg() -> dict | None:
    try:
        from .program import active
        return active().get("nutrition") or None
    except Exception:
        return None


def enabled() -> bool:
    return bool(cfg())


def _age_key(age) -> str:
    return "75" if (age or 80) >= 75 else "65_74"


def _sex_key(female) -> str:
    return "female" if female else "male"


def _pick(v, female, age):
    if not isinstance(v, dict):
        return v
    s, a = _sex_key(female), _age_key(age)
    for k in (f"{s}_{a}", s, a, "any"):
        if k in v:
            return v[k]
    return None


def k_guard(ctx: dict) -> str | None:
    """칼륨 보강 제외 사유 (없으면 None)"""
    dx = " ".join(str(x) for x in (ctx.get("diseases") or []))
    if re.search("신장|콩팥|신부전|투석", dx):
        return "신장질환"
    eg = ctx.get("egfr")
    try:
        if eg is not None and float(eg) < 45:
            return f"eGFR {float(eg):.0f}"
    except (TypeError, ValueError):
        pass
    for m in ctx.get("medications") or []:
        if K_GUARD_RE.search(str(m)):
            return f"약물({m})"
    return None


def diseases_of(ctx: dict) -> list:
    """V2 질환 보정 대상 — 에이전트와 같은 판정 (고혈압은 혈압 기준 포함)"""
    from .agents.domain import bp_hypertension
    dx = " ".join(str(x) for x in (ctx.get("diseases") or []))
    out = []
    if "당뇨" in dx or (ctx.get("dx_diabetes") or 0) >= 1:
        out.append("diabetes")
    if "고혈압" in dx or (ctx.get("dx_hypertension") or 0) >= 1 or bp_hypertension(ctx.get("sbp"), ctx.get("dbp")):
        out.append("hypertension")
    if "치매" in dx or (ctx.get("dx_dementia") or 0) >= 1:
        out.append("dementia")
    return out


def _weight(ctx: dict):
    from .agents.domain import adjusted_weight
    w = ctx.get("weight_kg")
    if not w:
        return None
    return adjusted_weight(w, ctx.get("height_cm"), ctx.get("bmi"), bool(ctx.get("female")))


def rule_specs(rules: list, ctx: dict, agent: str, src_default: str) -> list:
    from .agents.base import ConstraintSpec
    female, age = bool(ctx.get("female")), ctx.get("age") or 80
    guard = k_guard(ctx)
    out = []
    for r in rules or []:
        if r.get("k_guard") and guard:
            continue
        n, b, src = r["n"], r["b"], r.get("src") or src_default
        if "pctE" in r:
            out.append(ConstraintSpec(n, b, float(r["pctE"]), unit="pctE", kcal_per_g=KCAL[n], source=src, agent=agent))
            continue
        if "per_kg" in r:
            wt = _weight(ctx)
            v = r["per_kg"] * wt / 3 if wt else None
            fl = _pick(r.get("floor"), female, age)
            v = max(x for x in (v, fl) if x is not None) if (v is not None or fl is not None) else None
        else:
            v = _pick(r.get("v"), female, age)
        if v is None:
            continue
        if r.get("pm"):                                   # 권장·충분섭취량 ±pm 범위
            out.append(ConstraintSpec(n, "min", round(float(v) * (1 - r["pm"]), 1), source=src + f" (−{r['pm'] * 100:g}%)", agent=agent))
            out.append(ConstraintSpec(n, "max", round(float(v) * (1 + r["pm"]), 1), source=src + f" (+{r['pm'] * 100:g}%)", agent=agent))
            continue
        out.append(ConstraintSpec(n, b, round(float(v), 1), source=src, agent=agent))
    return out


def personal_specs(ctx: dict) -> tuple[list, list]:
    """어르신 1명 → (V2 기준 목록, 메모)"""
    c = cfg() or {}
    ver = c.get("version") or "V2"
    specs = rule_specs(c.get("base"), ctx, "program", f"{ver} 기준 식단")
    g = ctx.get("_program_group")
    if g and (c.get("cluster") or {}).get(g):
        specs += rule_specs(c["cluster"][g], ctx, "program", f"{ver} {g}")
    for d in diseases_of(ctx):
        specs += rule_specs((c.get("disease") or {}).get(d), ctx, DISEASE_AGENT[d], f"{ver} {d}")
    notes = []
    guard = k_guard(ctx)
    has_k = any(r.get("k_guard") for grp in [c.get("base") or []] + list((c.get("cluster") or {}).values())
                + list((c.get("disease") or {}).values()) for r in (grp or []))
    if guard and has_k:
        notes.append(f"칼륨 하한 적용 안 함 — {guard} (V2: eGFR 45 미만·칼륨 보존 이뇨제·ACE 억제제·ARB·신장질환은 칼륨 보강 제외)")
    return specs, notes


def micro_targets(ctx: dict) -> list:
    """치매 동반 시 미량영양소 하루 목표 (기록용)"""
    c = cfg() or {}
    if "dementia" not in diseases_of(ctx):
        return []
    female, age = bool(ctx.get("female")), ctx.get("age") or 80
    out = []
    for r in c.get("micro") or []:
        v = _pick(r.get("v"), female, age)
        if v is None:
            continue
        rp = r.get("range_pct", c.get("micro_range_pct", 0.10))     # [12/4] 권장·충분섭취량 ±10% 를 목표 범위로
        lo, hi = round(v * (1 - rp), 2), round(v * (1 + rp), 2)
        out.append({"항목": r["n"], "기준값": v, "하한": lo, "상한": hi, "단위": r.get("unit", ""),
                    "기준": f"{lo:g}~{hi:g} {r.get('unit', '')}/일 (권장·충분섭취량 {v:g} ±{rp * 100:g}%)",
                    "상태": "목표만 기록 (메뉴 DB 에 성분 없음 → 최적화·판정 대상 아님)"})
    return out


def target_energy(ctx: dict, body_outputs: dict, group: str | None = None) -> tuple:
    """→ (끼니 목표, 하한, 상한, 근거 문구)"""
    from .agents.domain import kdri
    c = cfg() or {}
    ec = c.get("energy") or {}
    female, age = bool(ctx.get("female")), ctx.get("age") or 80
    snack = float(body_outputs.get("energy_snack_day") or 0)
    if not snack:
        try:
            from .program import active
            if (active().get("energy") or {}).get("snacks_within_daily", True):
                from .snacks import daily_kcal
                snack = float(daily_kcal() or 0)
        except Exception:
            snack = 0.0
    eer = kdri(female, age)["energy"]
    e_eer = (eer - snack) / 3
    eer_txt = f"KDRI 에너지필요추정량 {eer} kcal" + (f" − 간식 {snack:.0f} kcal" if snack else "") + f" ÷ 3끼 = 끼니 {e_eer:.0f} kcal"
    e_w, w_txt = body_outputs.get("energy_by_weight"), body_outputs.get("energy_basis")
    mode = ec.get("mode", "weight")
    if mode == "eer":
        e, basis = e_eer, eer_txt
        if group in (ec.get("weight_groups") or []) and e_w and e_w > e:     # C2·C3: 체중 회복 (30 kcal/kg 이상)
            e, basis = e_w, w_txt + f" (체중 회복: {eer_txt.split(' = ')[0]} 보다 큼)"
    else:
        e, basis = (e_w, w_txt) if e_w else (e_eer, "체중 없음 → " + eer_txt)
    rng = ec.get("range")
    if rng:
        e2 = min(max(e, rng[0]), rng[1])
        if abs(e2 - e) > 0.5:
            basis += f" → 기준 범위({rng[0]}~{rng[1]} kcal) 안으로 {e2:.0f} kcal"
        e = e2
    e = round(e, 0)
    lo, hi = e * 0.9, e * 1.1
    if rng:
        lo, hi = max(lo, rng[0]), min(hi, rng[1])
    basis += f" · 허용 범위 {lo:.0f}~{hi:.0f} kcal (±10%)"
    return e, round(lo, 0), round(hi, 0), basis


def synthesize(assessments: list, ctx: dict) -> dict:
    """V2 종합 — manager.synthesize 와 같은 결과 형식. 질환 에이전트의 지침 기준값 대신 V2 표를 쓰고,
    문제(우선순위)·피할 식재료·메모는 에이전트 결과를 그대로 쓴다"""
    from .agents.base import rank_priorities
    from .agents.manager import resolve_constraints
    body = next(a for a in assessments if a.agent == "body")
    g = ctx.get("_program_group")
    e, lo, hi, basis = target_energy(ctx, body.outputs, g)
    specs, notes = personal_specs(ctx)
    chosen = resolve_constraints(specs, e)
    ver = (cfg() or {}).get("version") or "V2"
    for fld, val, lab in (("energy_min", lo, "−10%"), ("energy_max", hi, "+10%")):
        chosen[fld] = {"value": val, "agent": "body", "source": f"{ver} 에너지", "unit": "abs", "others": [],
                       "candidates": [{"agent": "body", "source": f"{ver} 에너지", "value": val, "note": f"목표 {e:.0f} kcal {lab}"}]}
    for v in chosen.values():
        v["soft"] = False
    for fld in chosen:
        n, b = fld.rsplit("_", 1)
        chosen[fld]["soft"] = (n, b) in SOFT
    avoid = [x for a in assessments if a.active for x in a.avoid]
    issues = rank_priorities([i.to_dict() for a in assessments if a.active for i in a.issues])
    return {"target_energy": e, "energy_basis": basis, "constraints": chosen, "specs": [x.to_dict() for x in specs],
            "avoid": [x.to_dict() for x in avoid], "priorities": issues,
            "notes": [n for a in assessments if a.active for n in a.notes] + notes,
            "standard": {"version": ver, "group": g, "diseases": diseases_of(ctx), "micro": micro_targets(ctx)}}


# ─────────────────────────── 공통 식단 (1단계) ───────────────────────────
def apply_common(bs) -> str | None:
    """BaseStandard 객체에 V2 공통 기준을 덮어씀 (예전 값은 모두 지우고 표에 있는 것만) → 설명 문구"""
    c = (cfg() or {}).get("common")
    if not c:
        return None
    fields = ("energy", "protein", "fat", "sat_fat", "sugar", "sodium", "potassium", "fiber", "carb", "vit_d")
    for n in fields:
        for b in ("min", "max"):
            setattr(bs, f"{n}_{b}", None)
            setattr(bs, f"daily_{n}_{b}", None)
    emin, emax = c["energy"]
    bs.energy_min, bs.energy_max = emin, emax
    bs.daily_energy_min, bs.daily_energy_max = emin * 3, emax * 3
    e_ref = c.get("energy_ref") or (emin + emax) / 2
    parts = [f"열량 {emin}~{emax} kcal"]
    for r in c.get("rules") or []:
        n, b = r["n"], r["b"]
        if "pctE" in r:
            v = r["pctE"] * e_ref / KCAL[n]
            parts.append(f"{n} {'≤' if b == 'max' else '≥'} {r['pctE'] * 100:g}%E({v:.1f} g)")
        elif r.get("pm"):
            v0 = r["v"]
            for bb, vv in (("min", v0 * (1 - r["pm"])), ("max", v0 * (1 + r["pm"]))):
                setattr(bs, f"{n}_{bb}", round(vv, 1))
                setattr(bs, f"daily_{n}_{bb}", round(vv * 3, 1))
            parts.append(f"{n} {v0 * (1 - r['pm']):g}~{v0 * (1 + r['pm']):g} ({v0:g} ±{r['pm'] * 100:g}%)")
            continue
        else:
            v = r["v"]
            parts.append(f"{n} {'≤' if b == 'max' else '≥'} {v:g}")
        setattr(bs, f"{n}_{b}", round(v, 1))
        setattr(bs, f"daily_{n}_{b}", round(v * 3, 1))
    return f"공통 식단 = {c.get('label', 'V2')} ({(cfg() or {}).get('version', 'V2')}, %E 는 끼니 {e_ref:.0f} kcal 기준 g 환산): " + ", ".join(parts)


# ─────────────────────────── 최종 검증 ───────────────────────────
def final_spec(p) -> list:
    """최종 검증용 끼니 기준 [(영양소, bound, 값, abs|pctE, 근거)] — 권장 기준은 근거 앞에 '[권장] '"""
    ctx = dict(getattr(p, "context", None) or {})
    specs, _ = personal_specs(ctx)
    best = {}
    for s in specs:
        key = (s.nutrient, s.bound, s.unit)
        if key not in best or (s.value < best[key].value if s.bound == "max" else s.value > best[key].value):
            best[key] = s
    out = []
    c = getattr(p, "constraint", None)
    if c is not None and getattr(c, "energy_min", None):
        out.append(("energy", "min", c.energy_min, "abs", "개인 목표 열량 −10%"))
    if c is not None and getattr(c, "energy_max", None):
        out.append(("energy", "max", c.energy_max, "abs", "개인 목표 열량 +10%"))
    for s in best.values():
        tag = "[권장] " if (s.nutrient, s.bound) in SOFT else ""
        out.append((s.nutrient, s.bound, s.value, s.unit, tag + (s.source or "V2")))
    return out
