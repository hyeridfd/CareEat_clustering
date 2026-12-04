# -*- coding: utf-8 -*-
"""[2026-12-03] 실증 프로그램 설정 — 과천시 실증(영양사 O · 질환 9유형) / 블루푸드 실증(영양사 X · 클러스터 유형)

  코드는 하나, 연구마다 다른 것은 설정 파일(diet/programs/<이름>.json)로만 둔다.
    base_standard   공통 식단 기준: kdri(일반식) | diabetes(일반식 + 식약처 당뇨 식단형 식사관리식품 규격 중 더 엄격한 값)
    typing          유형 배정: rule9(질환 A>B>C × 저작 3) | cluster(클러스터 — 모델 확정 전엔 임시 규칙) | disease_target(기존)
    substitution    유형별 대체찬 끼니 {유형: ["점심", "저녁"]} — 피할 식재료(알레르기·약물) 대체는 유형과 관계없이 항상
                    "every_meal_for_targets" = 기존 정책(당뇨·고혈압·치매 끼니마다 1개)
    products        대체찬 제품 표 (diet/data/ 아래 파일 이름)
    snacks          간식 (하루 영양 계산에 포함)
  요양원 → 프로그램: nursing_homes.program 열(있으면) → 없으면 설정의 homes_match(요양원 이름에 포함된 말) → default

  사용: 설계 한 번을 `with program.use(name):` 안에서 돌린다. 설정은 모듈 전역이라, 서로 다른 프로그램의 설계가
        동시에 섞이지 않도록 잠금으로 한 번에 하나씩 돌린다 (같은 서버에서 두 요양원이 동시에 설계하면 뒤의 것이 기다림).
"""
from __future__ import annotations

import hashlib
import json
import os
import threading
from contextlib import contextmanager

DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "programs")
_LOCK = threading.RLock()
_ACTIVE: dict | None = None


def load(name: str | None) -> dict:
    name = name or "default"
    path = os.path.join(DIR, f"{name}.json")
    if not os.path.exists(path):
        path, name = os.path.join(DIR, "default.json"), "default"
    raw = open(path, encoding="utf-8").read()
    cfg = json.loads(raw)
    cfg["name"] = name
    cfg["hash"] = hashlib.sha1(raw.encode("utf-8")).hexdigest()[:10]
    return cfg


def all_programs() -> list[dict]:
    return [load(f[:-5]) for f in sorted(os.listdir(DIR)) if f.endswith(".json")]


def for_home(sb, home_id) -> str:
    """요양원 → 프로그램 이름"""
    row = {}
    try:
        row = (sb.table("nursing_homes").select("*").eq("id", home_id).execute().data or [{}])[0]
    except Exception:
        pass
    if row.get("program"):
        return str(row["program"])
    name = str(row.get("name") or "")
    for cfg in all_programs():
        if any(k and k in name for k in cfg.get("homes_match") or []):
            return cfg["name"]
    return "default"


@contextmanager
def use(name: str | None):
    global _ACTIVE
    with _LOCK:
        prev = _ACTIVE
        _ACTIVE = load(name)
        try:
            yield _ACTIVE
        finally:
            _ACTIVE = prev


def active() -> dict:
    return _ACTIVE or load("default")


def info() -> dict:
    a = active()
    return {"name": a["name"], "label": a.get("label"), "version": a.get("version"), "hash": a["hash"],
            "base_standard": a.get("base_standard"), "typing": a.get("typing"), "substitution": a.get("substitution"),
            "products": a.get("products"), "snacks": a.get("snacks")}


# ─────────────────────────── 유형 ───────────────────────────
def _texture_level(p) -> int:
    side = str(getattr(p, "meal_texture_side", "") or "")
    rice = str(getattr(p, "meal_texture_rice", "") or "")
    if "갈" in side or "갈" in rice or "퓨레" in side or "무스" in side:
        return 3
    if "다진" in side or "다짐" in side or "잘게" in side:
        return 2
    return 1


TEXTURE_LABEL = {1: "일반식", 2: "다진식", 3: "갈은식"}


def resident_type(p) -> dict:
    """어르신 → {code, label, group, texture} (프로그램 유형 규칙)"""
    a = active()
    t = _texture_level(p)
    dx = [str(d) for d in (getattr(p, "diseases", None) or [])]
    if a.get("typing") == "rule9":
        g = "A" if any("당뇨" in d for d in dx) else "B" if any("고혈압" in d for d in dx) else "C"
        code = f"유형{({'A': 0, 'B': 1, 'C': 2}[g]) + 1 + (t - 1) * 3}"
        return {"code": code, "group": g, "texture": TEXTURE_LABEL[t],
                "label": f"{code} ({a['types'][g]['label']}·{TEXTURE_LABEL[t]})"}
    if a.get("typing") == "cluster":
        fixed = cluster_of(p)                         # 클러스터 결과 파일이 있으면 그 값
        if fixed and fixed in (a.get("types") or {}):
            return {"code": fixed, "group": fixed, "texture": TEXTURE_LABEL[t],
                    "label": f"{a['types'][fixed]['label']}·{TEXTURE_LABEL[t]}"}
        ctx = getattr(p, "context", None) or {}
        sf = ctx.get("mna_sf") if isinstance(ctx, dict) else None
        bmi = getattr(p, "bmi", None)
        if t >= 2:
            g = "C3"
        elif (bmi is not None and bmi < 18.5) or (sf is not None and sf <= 11):
            g = "C2"
        else:
            g = "C1"
        return {"code": g, "group": g, "texture": TEXTURE_LABEL[t],
                "label": f"{a['types'][g]['label']}·{TEXTURE_LABEL[t]} (임시 규칙)"}
    from .substitute_agent import is_target
    return {"code": "대상" if is_target(p) else "-", "group": "target" if is_target(p) else "-",
            "texture": TEXTURE_LABEL[t], "label": "질환 대상(당뇨·고혈압·치매)" if is_target(p) else "-"}


def substitute_meals(p) -> set | None:
    """이 어르신이 대체찬을 받는 끼니 (집합) · None = 기존 정책(대상이면 모든 끼니)"""
    sub = active().get("substitution")
    if not isinstance(sub, dict):
        return None
    return set(sub.get(resident_type(p)["group"]) or [])


def is_sub_meal(p, meal: str) -> bool:
    """이 어르신·끼니에 '의무 대체찬 1개'가 있는가"""
    meals = substitute_meals(p)
    if meals is None:
        from .substitute_agent import is_target
        return is_target(p)
    return meal in meals


def is_sub_person(p) -> bool:
    meals = substitute_meals(p)
    if meals is None:
        from .substitute_agent import is_target
        return is_target(p)
    return bool(meals)


def products_path() -> str:
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", active().get("products") or "products.json")


# ─────────────────────────── 대체찬 기능 기준 ───────────────────────────
def _has_kidney(p) -> bool:
    return any("신장" in str(d) for d in (getattr(p, "diseases", None) or [])) or bool(getattr(p, "kidney_type", None))


def product_rule(p) -> dict:
    """이 어르신 유형의 제품 기준 (설정 product_rules[유형]) — 없으면 {}"""
    rules = active().get("product_rules") or {}
    g = resident_type(p)["group"]
    out = dict(rules.get(g) or {})
    dx = " ".join(str(d) for d in (getattr(p, "diseases", None) or [])) + (" 치매" if getattr(p, "dementia", False) else "")
    for k, v in rules.items():                       # "C2+고혈압" 처럼 유형+질환 조합 규칙은 덧붙임 (태그는 합침)
        if "+" in k:
            grp, dis = k.split("+", 1)
            if grp == g and dis in dx:
                for kk, vv in (v or {}).items():
                    if kk.endswith("_tags"):
                        out[kk] = list(dict.fromkeys((out.get(kk) or []) + list(vv)))
                    else:
                        out[kk] = vv
    return out


def filter_products(p, prods: list, key=lambda x: x) -> list:
    """[12/3] 유형별 제품 기준으로 대체찬 후보 거르기
    · min_<영양소> / max_<영양소>  (제품 1회 배식량 기준, 예: min_protein 10 · max_sodium 500)  — 반드시
    · require_tags                  제품 tags 에 하나라도 있어야 함 (제품 표에 tags 가 하나도 없으면 아직 적용 안 함)
    · prefer_tags                   있으면 그 제품만, 하나도 없으면 전체
    · potassium_boost               칼륨 많은 순으로 앞의 절반만 — 신장질환 어르신은 적용하지 않음
    기준에 맞는 제품이 하나도 없으면 원래 후보 그대로 (대체찬을 못 받는 일은 없게) — 결과에 '기준 완화'로 남지 않으니 설정 검토 시 주의"""
    rule = product_rule(p)
    if not rule or not prods:
        return prods
    items = [(x, key(x)) for x in prods]
    tagged = any((m or {}).get("tags") for _, m in items)
    out = []
    for x, m in items:
        ok = True
        for k, v in rule.items():
            if k.startswith("min_") and v is not None:
                ok &= float((m or {}).get(k[4:]) or 0) >= v
            elif k.startswith("max_") and v is not None:
                ok &= float((m or {}).get(k[4:]) or 0) <= v
        if ok and tagged and rule.get("require_tags"):
            ok = bool(set((m or {}).get("tags") or []) & set(rule["require_tags"]))
        if ok:
            out.append((x, m))
    if not out:
        return prods
    if tagged and rule.get("prefer_tags"):
        pref = [(x, m) for x, m in out if set((m or {}).get("tags") or []) & set(rule["prefer_tags"])]
        out = pref or out
    if rule.get("potassium_boost") and not _has_kidney(p) and len(out) > 2:
        out = sorted(out, key=lambda t: -float((t[1] or {}).get("potassium") or 0))[: max(2, len(out) // 2)]
    return [x for x, _ in out]


# ─────────────────────────── 클러스터 결과 파일 ───────────────────────────
_CLUSTERS: dict = {}


def cluster_of(p) -> str | None:
    """설정 cluster_model = data/ 아래 CSV (열: elderly_id 또는 식별번호, cluster) — 있으면 그 결과, 없으면 None"""
    path = active().get("cluster_model")
    if not path:
        return None
    full = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", path)
    if full not in _CLUSTERS:
        m = {}
        try:
            import csv
            with open(full, encoding="utf-8-sig") as f:
                for row in csv.DictReader(f):
                    k = (row.get("elderly_id") or row.get("식별번호") or "").strip()
                    c = (row.get("cluster") or row.get("클러스터") or "").strip()
                    if k and c:
                        m[k] = c if c.upper().startswith("C") else f"C{c}"
        except FileNotFoundError:
            print(f"  [프로그램] 클러스터 파일 없음: {full} → 임시 규칙")
        _CLUSTERS[full] = m
    return _CLUSTERS[full].get(str(p.name))


# ─────────────────────────── 물성(식사형태) 표기 ───────────────────────────
def texture_suffix(p, slot: str) -> str:
    """메뉴명 뒤 식사형태 표기 — 밥: _죽·_갈죽 / 주찬·부찬·김치: _다진찬·_갈찬 (일반은 표기 없음)"""
    if slot == "밥":
        rice = str(getattr(p, "meal_texture_rice", "") or "")      # 죽 메뉴로 이미 바뀐 경우는 pipeline 에서 표기 생략
        return "_갈죽" if "갈" in rice else "_죽" if "죽" in rice or "미음" in rice else ""
    if slot in ("주찬", "부찬1", "부찬2", "김치"):
        t = _texture_level(p)
        return {2: "_다진찬", 3: "_갈찬"}.get(t, "")
    return ""
