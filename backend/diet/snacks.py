# -*- coding: utf-8 -*-
"""[2026-12-03] 질환 간식 — 실증 프로그램 설정(snacks)대로 하루 N회(기본 오전·오후) 간식을 어르신별로 정한다

  간식 묶음 (질환 우선순위: 당뇨 > 고혈압 > 치매 > 일반) × 식사형태(일반 / 부드러운 것만)
    · 묶음마다 날짜·시간대별로 간식 1가지를 고른다 (주방이 준비할 가짓수를 줄이려고 같은 묶음은 같은 간식)
    · 그 간식이 어떤 어르신에게 피할 식재료(알레르기·약물)면 그 어르신만 다음 순위 간식으로
  고르는 기준 (설정 snacks.rules[묶음], 1회 제공량 기준)
    · max_sugar · max_sodium · min_protein … 반드시 / prefer_brain(치매): 뇌건강 식재료(생선·견과·베리 등) 우선
    · 열량: 목표(kcal_target)에 가깝게 — 메뉴 1인분이 크면 0.5·0.75 인분으로 (kcal_range 안)
    · 같은 묶음에서 no_repeat_days 일 안에 같은 간식 반복 금지 · 같은 날 오전·오후 다르게
    · 다진·갈은 식사형태 어르신: 부드러운 간식만 (죽·미음·푸딩·무스·스무디·주스·셰이크·요거트·두유·우유·수프)
      떡·견과·쿠키·빵처럼 씹기 어렵거나 목에 걸리기 쉬운 것은 제외
  간식 후보 (snacks.source)
    · pool_간식  메뉴 풀(pool.json)의 '간식' 칸 (레시피 기반) — 제품 목록을 받기 전 임시
    · <파일명>.json  diet/data/ 아래 간식 제품 표 ([{menu_name, weight, energy, protein, sugar, sodium, …, tags}])
  결과 {by_resident: {어르신: [{day, time, menu, portion, grams, energy, …}]}, groups, rules, note}
  하루 영양(최종 검증 KDRI 하루 판정 · 영양 품질)에 더한다. 끼니 판정(식약처 끼니 규격)에는 넣지 않는다.
"""
from __future__ import annotations

import json
import os
import re
from collections import defaultdict

NUT = ("energy", "carb", "protein", "fat", "sat_fat", "sugar", "fiber", "sodium", "potassium")
SOFT = re.compile(r"(죽|미음|푸딩|무스|스무디|주스|쥬스|셰이크|쉐이크|요거트|요구르트|두유|우유|라떼|수프|스프|젤리|식혜|퓨레|퓌레|크림)")
HARD = re.compile(r"(떡|인절미|견과|아몬드|땅콩|호두|쿠키|과자|칩|강정|바$|빵|바게트|토스트|샌드위치|피자|튀김|크로켓|누룽지|엿|캔디|사탕|김밥|만두|전$|뻥튀기|시리얼|그래놀라|팝콘)")
ALCOHOL = re.compile(r"(막걸리|와인|맥주|소주|사케|청주|칵테일|모히토|하이볼|리큐르|럼|위스키|샹그리아|뱅쇼|술)")
PORTIONS = (0.5, 0.75, 1.0)


def _v(x):
    try:
        return float(x or 0)
    except (TypeError, ValueError):
        return 0.0


def daily_kcal(cfg: dict | None = None) -> float:
    """간식 하루 열량 (목표 열량 × 횟수) — 개인 하루 열량에 간식을 포함할 때 끼니 몫에서 뺀다"""
    if cfg is None:
        try:
            from .program import active
            cfg = active().get("snacks") or {}
        except Exception:
            cfg = {}
    return float(cfg.get("per_day") or 0) * float(cfg.get("kcal_target") or 150) if cfg.get("per_day") else 0.0


def snack_group(p) -> str:
    dx = " ".join(str(d) for d in (getattr(p, "diseases", None) or []))
    if "당뇨" in dx:
        return "당뇨"
    if "고혈압" in dx:
        return "고혈압"
    if getattr(p, "dementia", False) or "치매" in dx:
        return "치매"
    return "일반"


def _soft_needed(p) -> bool:
    from .program import _texture_level
    return _texture_level(p) >= 2


def candidates(cfg: dict, pool: dict) -> list:
    src = cfg.get("source") or "pool_간식"
    if src == "pool_간식":
        return list(pool.get("간식") or [])
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", src)
    try:
        return json.load(open(path, encoding="utf-8"))
    except Exception as e:
        print(f"  [간식] 후보 파일을 읽지 못함 ({src}): {e} → 메뉴 풀 간식")
        return list(pool.get("간식") or [])


def _fit(m, rule: dict, target: float, lo: float, hi: float):
    """간식 메뉴 → (점수, 인분) 또는 None (규칙 위반)"""
    best = None
    for k in PORTIONS:
        e = _v(m.get("energy")) * k
        if not (lo <= e <= hi):
            continue
        ok = True
        for key, val in rule.items():
            if val is None:
                continue
            if key.startswith("max_"):
                ok &= _v(m.get(key[4:])) * k <= val
            elif key.startswith("min_"):
                ok &= _v(m.get(key[4:])) * k >= val
        if not ok:
            continue
        sc = abs(e - target) / target + (0.05 if k != 1.0 else 0)
        if best is None or sc < best[0]:
            best = (sc, k)
    return best


def plan(records: list, profiles: list, pool: dict, cfg: dict) -> dict | None:
    """하루 N회 질환 간식 → {by_resident, groups, rules, note}"""
    n = int(cfg.get("per_day") or 0)
    if n <= 0:
        return None
    from .substitute_agent import safety_hits, _brain_tag, _day_no
    times = list(cfg.get("times") or ["오전간식", "오후간식", "저녁간식"])[:n]
    target = float(cfg.get("kcal_target") or 150)
    lo, hi = (cfg.get("kcal_range") or [80, 250])[:2]
    rules = cfg.get("rules") or {}
    gap = int(cfg.get("no_repeat_days") or 7)
    cands = [m for m in candidates(cfg, pool) if _v(m.get("energy")) > 0 and _v(m.get("weight")) > 0]
    days = sorted({r["일차"] for r in records}, key=_day_no)
    members = defaultdict(list)
    for p in profiles:
        members[(snack_group(p), _soft_needed(p))].append(p)
    ranked = {}                                         # 묶음 → [(점수, 인분, 메뉴)] 좋은 순
    for (g, soft), ps in members.items():
        rule = {k: v for k, v in (rules.get(g) or {}).items() if k.startswith(("max_", "min_"))}
        lst = []
        for m in cands:
            nm = str(m.get("menu_name") or "")
            if ALCOHOL.search(nm) or (soft and (not SOFT.search(nm) or HARD.search(nm))):
                continue                                # 술 들어간 음료 제외 · 부드러운 것만 (다진·갈은 식사형태)
            f = _fit(m, rule, target, lo, hi)
            if f is None:
                continue
            sc = f[0] - (0.3 if (rules.get(g) or {}).get("prefer_brain") and _brain_tag(m) else 0)
            lst.append((sc, f[1], m))
        lst.sort(key=lambda t: (t[0], str(t[2].get("menu_name"))))
        ranked[(g, soft)] = lst
    by_res = defaultdict(list)
    groups = {}
    for (g, soft), ps in members.items():
        lst = ranked[(g, soft)]
        last = {}
        rows = []
        for d in days:
            dn = _day_no(d)
            today = set()
            for t in times:
                pick = next(((sc, k, m) for sc, k, m in lst
                             if m["menu_name"] not in today and dn - last.get(m["menu_name"], -999) >= gap), None) \
                    or next(((sc, k, m) for sc, k, m in lst if m["menu_name"] not in today), None)
                if pick is None:
                    continue
                _, k, m = pick
                today.add(m["menu_name"]); last[m["menu_name"]] = dn
                rows.append({"day": d, "time": t, "menu": m["menu_name"]})
                for p in ps:
                    kk, mm = k, m
                    if getattr(p, "avoid", None) and safety_hits(m, p):        # 이 어르신만 다음 순위의 안전한 간식
                        alt = next(((k2, m2) for _, k2, m2 in lst if m2["menu_name"] not in today and not safety_hits(m2, p)), None)
                        if alt is None:
                            by_res[p.name].append({"day": d, "time": t, "menu": None, "note": "안전한 간식 없음 — 영양사 확인"})
                            continue
                        kk, mm = alt
                    by_res[p.name].append({"day": d, "time": t, "menu": mm["menu_name"], "portion": kk,
                                           "grams": round(_v(mm.get("weight")) * kk, 1),
                                           "cost": round(_v(mm.get("cost")) * kk, 1),
                                           **{x: round(_v(mm.get(x)) * kk, 2) for x in NUT},
                                           "_item": {"menu_name": mm["menu_name"], "menu_code": mm.get("menu_code"),
                                                     "category": "간식", "weight": _v(mm.get("weight")),
                                                     **{x: _v(mm.get(x)) for x in NUT}}})
        groups[f"{g}{'·부드러운 것' if soft else ''}"] = {"members": len(ps), "candidates": len(lst), "plan": rows[:6]}
    return {"times": times, "by_resident": dict(by_res), "groups": groups,
            "rules": {"kcal_target": target, "kcal_range": [lo, hi], "no_repeat_days": gap, **rules},
            "source": cfg.get("source") or "pool_간식", "note": cfg.get("_note")}


def day_totals(snacks: dict | None, eid: str) -> dict:
    """{일차: {영양소: 합}} — 최종 검증·영양 품질의 하루 합에 더한다"""
    out = defaultdict(lambda: defaultdict(float))
    for x in ((snacks or {}).get("by_resident") or {}).get(eid, []):
        if x.get("menu"):
            for k in NUT:
                out[x["day"]][k] += x.get(k) or 0
    return out


def strip(snacks: dict | None) -> dict | None:
    """결과 저장용 (내부 _item 제거)"""
    if not snacks:
        return snacks
    return {**snacks, "by_resident": {e: [{k: v for k, v in x.items() if k != "_item"} for x in rows]
                                      for e, rows in snacks["by_resident"].items()}}
