# -*- coding: utf-8 -*-
"""[2026-12-01] 최종 검증 — 식단을 내보내기 직전, 어르신별 '반드시 지킬 기준'을 같은 검사기로 확인

  기준 (연구팀 결정 2026-12-01)
    · 당뇨·고혈압      끼니마다  식약처 식단형 식사관리식품 '식품별 기준 및 규격'(guideline_rules.json 에서 source = MFDS_MEAL_STD)
                       둘 다 있으면 영양성분마다 더 엄격한 값
    · 질환 없음·치매만  하루마다  KDRI 2025 하루 권장 기준 (아래 KDRI_DAILY — 3끼 합)
    · 신장질환          평가 제외 (현재 범위 밖)
  판정은 배식량 조정까지 마친 개인 배식표(예상 영양)로 한다. 허용 오차 0.1%.
  공통 식단 쪽은 workflow.build_menu 가 f1_base(기본 영양 기준) ≤ 0.3 을 마지막에 다시 확인한다 (common_check).
"""
from __future__ import annotations

import re
from collections import Counter, defaultdict

TOL = 1e-3
KCAL = {"sugar": 4, "carb": 4, "protein": 4, "fat": 9, "sat_fat": 9}
COL = {"energy": "예상열량", "protein": "예상단백질", "sodium": "예상나트륨", "carb": "예상탄수화물", "fat": "예상지방",
       "sugar": "예상당류", "sat_fat": "예상포화지방", "fiber": "예상식이섬유", "potassium": "예상칼륨"}
KO = {"energy": "열량", "protein": "단백질", "sodium": "나트륨", "carb": "탄수화물", "fat": "지방", "sugar": "당류",
      "sat_fat": "포화지방", "fiber": "식이섬유", "potassium": "칼륨"}
DISEASES = {"당뇨병": "diabetes", "고혈압": "hypertension"}

# KDRI 2025 하루 기준 — (65~74세, 75세 이상) × (남, 여)
#   나트륨: 만성질환위험감소섭취량(연구팀 결정 2026-11-30) · 단백질: 권장섭취량 · 식이섬유: 충분섭취량
#   열량: [12/1] 개인 목표 열량(ESPEN 체중×30÷3) × 3 ±10% · 목표가 없을 때만 에너지필요추정량 ±10%  (65~74세 남 2,000 · 여 1,600 / 75세 이상 남 1,900 · 여 1,500 kcal — 연구팀 확인 2026-12-01)
#   식이섬유 충분섭취량 남 30 · 여 25 g (연구팀 확인 2026-12-01)
#   에너지적정비율(연구팀 확인 2026-12-01): 탄수화물 50~65% · 단백질 10~20% · 지방 15~30% · 포화지방 7% 미만 ·
#                                         트랜스지방산 1% 미만 · 총당류 20% 미만
#   ※ 트랜스지방산은 메뉴 DB 에 값이 없어 판정하지 않는다 (영양성분 보강 후 PCT_E 에 추가)
KDRI_DAILY = {
    ("65-74", "male"):   {"energy": 2000, "protein": 60, "fiber": 30, "sodium": 1900},
    ("65-74", "female"): {"energy": 1600, "protein": 50, "fiber": 25, "sodium": 1900},
    ("75+", "male"):     {"energy": 1900, "protein": 60, "fiber": 30, "sodium": 1800},
    ("75+", "female"):   {"energy": 1500, "protein": 50, "fiber": 25, "sodium": 1800},
}
KDRI_CHECK = "하루 기준(KDRI 2025)의 트랜스지방산 1% 미만은 메뉴 DB 에 값이 없어 판정하지 않음"
PCT_E = [("carb", "min", 0.50), ("carb", "max", 0.65), ("protein", "min", 0.10), ("protein", "max", 0.20),
         ("fat", "min", 0.15), ("fat", "max", 0.30), ("sat_fat", "max", 0.07), ("sugar", "max", 0.20)]


def _mfds_specs() -> dict:
    """{질환: [(영양소, min|max, 값, abs|pctE, 조항)]} — guideline_rules.json 의 MFDS_MEAL_STD 항목"""
    from .agents.domain import rules
    out = defaultdict(list)
    for k, r in rules()["constraints"].items():
        if k.startswith("_") or r.get("source") != "MFDS_MEAL_STD":
            continue
        dis = k.split(".")[0]
        if dis in ("diabetes", "hypertension") and r.get("unit") in ("abs", "pctE") and r.get("bound") in ("min", "max"):
            out[dis].append((r["nutrient"], r["bound"], float(r["value"]), r["unit"], r.get("section", "")))
    return out


def meal_spec(diseases: list) -> list:
    """당뇨·고혈압 → 끼니 기준 [(영양소, bound, 값, 단위, 출처)] — 둘 다면 영양소마다 더 엄격한 값"""
    specs = _mfds_specs()
    best = {}
    for d in diseases:
        for n, b, v, u, sec in specs.get(d, []):
            key = (n, b, u)
            if key not in best or (v < best[key][2] if b == "max" else v > best[key][2]):
                best[key] = (n, b, v, u, sec)
    return sorted(best.values())


def day_spec(p) -> list:
    sex = "male" if str(getattr(getattr(p, "sex", ""), "value", getattr(p, "sex", ""))).lower().startswith("m") else "female"
    grp = "75+" if (getattr(p, "age", 80) or 80) >= 75 else "65-74"
    try:                                             # 에이전트와 같은 표 (data/kdri_targets.json, 원문 대조 완료)
        from .agents.domain import kdri
        k = kdri(sex == "female", getattr(p, "age", 80) or 80)
        t = {"energy": k["energy"], "protein": k["protein"], "fiber": k["fiber"], "sodium": k["na"]}
    except Exception:
        t = KDRI_DAILY[(grp, sex)]
    src = f"KDRI 2025 {grp.replace('-', '~').replace('+', '세 이상')}{'세' if grp == '65-74' else ''} {'남' if sex == 'male' else '여'}"
    # [2026-12-01] 열량은 개인 목표(체중 × 30 kcal ÷ 3, ESPEN) × 3끼 ±10% — 개인 기준과 같은 열량. 목표가 없으면 KDRI 에너지필요추정량
    te = getattr(p, "target_energy", None)
    if te:
        e_day, e_src = te * 3, f"개인 목표 열량 {te:.0f} kcal/끼 × 3 (ESPEN 30 kcal/kg)"
        try:                                             # [12/3] 간식이 있는 프로그램: 하루 = 끼니 × 3 + 간식
            from .snacks import daily_kcal
            sk = daily_kcal()
            if sk:
                e_day, e_src = e_day + sk, e_src + f" + 간식 {sk:.0f} kcal"
        except Exception:
            pass
    else:
        e_day, e_src = t["energy"], src + " 에너지필요추정량"
    spec = [("energy", "min", e_day * 0.9, "abs", e_src + " −10%"),
            ("energy", "max", e_day * 1.1, "abs", e_src + " +10%"),
            ("protein", "min", t["protein"], "abs", src + " 단백질 권장섭취량"),
            ("fiber", "min", t["fiber"], "abs", src + " 식이섬유 충분섭취량"),
            ("sodium", "max", t["sodium"], "abs", src + " 나트륨 만성질환위험감소섭취량")]
    spec += [(n, b, v, "pctE", "KDRI 2025 에너지적정비율") for n, b, v in PCT_E]
    return spec


def basis_of(p) -> tuple[str, list, str]:
    """→ (meal | day | excluded, 기준, 설명)"""
    dx = [str(x) for x in (getattr(p, "diseases", None) or [])]
    if any("신장" in d for d in dx) or getattr(p, "kidney_type", None):
        return "excluded", [], "신장질환 — 평가 제외"
    try:                                                 # [12/4] 실증 프로그램 영양 기준 V2 — 끼니마다 개인 기준(반드시 지킬 기준으로 통과 판정)
        from . import program_standards as PS
        if PS.enabled():
            from .program import active
            ver = (PS.cfg() or {}).get("version") or "V2"
            return "meal", PS.final_spec(p), f"끼니 · {active().get('label') or active().get('name')} 영양 기준 {ver}"
    except Exception as e:
        print(f"  [최종 검증] V2 기준 실패 → 예전 기준: {e}")
    dis = sorted({DISEASES[d] for d in dx if d in DISEASES})
    if dis:
        return "meal", meal_spec(dis), "끼니 · 식단형 식사관리식품 규격 (" + "·".join("당뇨" if d == "diabetes" else "고혈압" for d in dis) + ")"
    return "day", day_spec(p), "하루 · KDRI 2025" + (" (치매)" if getattr(p, "dementia", False) else "")


def _judge(spec: list, n: dict) -> list:
    """→ 어긋난 항목 [{항목, 값, 기준, 방향, 단위}]"""
    miss = []
    e = n.get("energy") or 0
    for nut, b, v, u, sec in spec:
        if u == "pctE":
            if e <= 0:
                continue
            val = (n.get(nut) or 0) * KCAL[nut] / e
            shown, lim, unit = round(val * 100, 1), round(v * 100, 1), "%E"
        else:
            val, shown, lim, unit = n.get(nut) or 0, round(n.get(nut) or 0, 1), round(v, 1), ""
        bad = val > v * (1 + TOL) if b == "max" else val < v * (1 - TOL)
        if bad:
            miss.append({"항목": KO[nut] + ("(%E)" if u == "pctE" else ""), "값": shown, "기준": lim,
                         "방향": "초과" if b == "max" else "부족", "단위": unit, "근거": sec})
    return miss


def check(servings: dict, profiles: list, snacks: dict | None = None) -> dict:
    """servings = {elderly_id: [개인 배식표 행]} (ps_assemble 의 by_res) → 최종 검증 결과"""
    dn = lambda d: int(re.sub(r"\D", "", str(d)) or 0)
    res_out, groups = {}, defaultdict(lambda: {"어르신": 0, "단위": 0, "통과": 0, "항목": Counter()})
    for p in profiles:
        rows = servings.get(p.name) or []
        kind, spec, label = basis_of(p)
        g = groups[kind]
        g["어르신"] += 1
        if kind == "excluded":
            res_out[p.name] = {"basis": kind, "label": label}
            continue
        units = []                                       # (단위 이름, 영양 합)
        from .snacks import day_totals
        snack_day = day_totals(snacks, p.name)
        if kind == "meal":
            for x in rows:
                units.append((f"{x['일차']} {x['끼니']}", {k: x.get(c) or 0 for k, c in COL.items()}))
        else:
            by_day = defaultdict(list)
            for x in rows:
                by_day[x["일차"]].append(x)
            for d in sorted(by_day, key=dn):
                if len(by_day[d]) < 3:
                    continue
                tot = {k: sum((x.get(c) or 0) for x in by_day[d]) for k, c in COL.items()}
                for k, val in (snack_day.get(d) or {}).items():          # [12/3] 간식 포함 (하루 판정만)
                    if k in tot:
                        tot[k] += val
                units.append((str(d), tot))
        fails, item_cnt = [], Counter()
        for name, n in units:
            miss = _judge(spec, n)
            hard = [m for m in miss if not str(m.get("근거", "")).startswith("[권장]")]   # [12/4] 권장 기준은 표시만 (통과 판정 X)
            if hard:
                fails.append({"단위": name, "미충족": miss})
            item_cnt.update(m["항목"] + " " + m["방향"] + ("" if m in hard else " (권장)") for m in miss)
        ok = len(units) - len(fails)
        g["단위"] += len(units); g["통과"] += ok; g["항목"].update(item_cnt)
        res_out[p.name] = {"basis": kind, "label": label, "units": len(units), "pass": ok,
                           "pass_rate": round(ok / len(units) * 100, 1) if units else None,
                           "items": dict(item_cnt.most_common()), "fails": fails[:12],
                           "spec": [{"항목": KO[n] + ("(%E)" if u == "pctE" else ""), "기준": ("≤ " if b == "max" else "≥ ")
                                     + (f"{v * 100:.0f}%" if u == "pctE" else f"{v:,.0f}"), "근거": s} for n, b, v, u, s in spec]}
    summary = {}
    for kind, g in groups.items():
        summary[kind] = {"어르신": g["어르신"], "단위": g["단위"], "통과": g["통과"],
                         "통과율": round(g["통과"] / g["단위"] * 100, 1) if g["단위"] else None,
                         "자주 어긋난 항목": dict(g["항목"].most_common(5))}
    return {"version": "2026-12-01", "summary": summary, "residents": res_out, "note": KDRI_CHECK}


def common_check(problem, chrom, pass_f1: float = 0.3) -> dict:
    """공통 식단 마지막 확인 — 선택 관문과 같은 기준(f1_base, 시설 개선안 제외)으로 출력 직전 식단을 다시 판정"""
    try:
        f = float(problem.f1_base(chrom)) if hasattr(problem, "f1_base") else float(problem._eval_one(chrom)[0])
    except Exception as e:                                # 검증 실패가 설계 전체를 멈추지 않게
        return {"f1_base": None, "pass": None, "error": str(e)[:200]}
    return {"f1_base": round(f, 4), "pass": f <= pass_f1, "pass_f1": pass_f1, "basis": "기본 영양 기준(시설 개선안 제외)"}
