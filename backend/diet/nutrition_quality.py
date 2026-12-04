# -*- coding: utf-8 -*-
"""[2026-12-01] 식단 영양 품질 — 전체 영양성분 · NAR/MAR · DDS (공통 식단 · 개별 식단 · 연구용 비교)

  전체 영양성분  열량·탄수화물·단백질·지방·포화지방·당류·식이섬유·나트륨·칼륨 (메뉴 풀 값)
                 + 칼슘·철·인·비타민 A·티아민·리보플라빈·니아신·비타민 C (레시피 원재료 × 식품영양성분 DB 로 메뉴마다 계산)
  NAR (영양소 적정도)   하루 섭취(제공)량 ÷ KDRI 2025 권장섭취량(없으면 충분섭취량), 1 을 넘으면 1
                         어르신 성별·연령대(65~74세 / 75세 이상)별 값 = data/kdri_targets.json (원문 대조 완료)
  MAR (평균 영양소 적정도) 9개 영양소 NAR 의 평균 — 단백질·칼슘·인·철·비타민 A·티아민·리보플라빈·니아신·비타민 C
                         (식이섬유·칼륨 NAR 은 참고로 따로 보여 주고 MAR 에는 넣지 않음)
  DDS (식이다양성지수)   하루 5개 식품군 중 섭취(제공)한 군의 수 (0~5) — Kant(1993) 5군, 국내 노인 연구와 같은 최소량
                         곡류(곡류·감자 및 전분류) · 고기·생선·달걀·콩류(육류·어패류·난류·두류·견과 및 종실류)
                         · 채소류(채소·해조·버섯) · 과일류 · 우유·유제품류
                         군별 최소량: 고체 30 g, 우유·유제품 60 g — 이보다 적으면 그 군을 먹은 것으로 세지 않음
                         양념·유지·당류·차류는 어느 군에도 넣지 않음
  식품군·미량영양소 계산
    · 메뉴  레시피 원재료(영양성분 계산용 중량)의 식품코드 → 원재료성 식품 DB(식품대분류명·영양성분)
            가공식품(P·D 코드)은 통합 DB 의 칼슘·철·칼륨만 있고 비타민은 없어 0 으로 둔다 (양념류가 대부분 — 한계로 보고)
            식품군도 가공식품은 원재료명 키워드로 정한다 (두부→콩류, 어묵·햄→고기·생선, 배추김치→채소 등)
    · 배식량이 달라지면 메뉴 1인분(원재료 중량 합) 대비 비율로 늘리고 줄인다
    · 고령친화식품(대체찬)·죽·백김치  원재료 정보가 없어 미량영양소는 0, 식품군은 이름으로 추정 (estimated 표시)
  캐시: data/menu_quality.json (레시피·DB 가 바뀌면 python -m diet.nutrition_quality --rebuild)
"""
from __future__ import annotations

import json
import os
import re
from collections import defaultdict
from functools import lru_cache

import pandas as pd

DATA = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")
CACHE = os.path.join(DATA, "menu_quality.json")
VERSION = "2026-12-01"

# 미량영양소: 키 → (DB 열, KDRI 키)
MICRO = {"ca": "칼슘(mg)", "fe": "철(mg)", "p": "인(mg)", "va": "비타민 A(μg RAE)", "b1": "티아민(mg)",
         "b2": "리보플라빈(mg)", "b3": "니아신(mg)", "vc": "비타민 C(mg)"}
MACRO = ("energy", "carb", "protein", "fat", "sat_fat", "sugar", "fiber", "sodium", "potassium")
KO = {"energy": "열량(kcal)", "carb": "탄수화물(g)", "protein": "단백질(g)", "fat": "지방(g)", "sat_fat": "포화지방(g)",
      "sugar": "당류(g)", "fiber": "식이섬유(g)", "sodium": "나트륨(mg)", "potassium": "칼륨(mg)",
      "ca": "칼슘(mg)", "fe": "철(mg)", "p": "인(mg)", "va": "비타민 A(μg RAE)", "b1": "티아민(mg)",
      "b2": "리보플라빈(mg)", "b3": "니아신(mg)", "vc": "비타민 C(mg)"}
MAR_KEYS = ("protein", "ca", "p", "fe", "va", "b1", "b2", "b3", "vc")
NAR_EXTRA = ("fiber", "potassium")
KDRI_KEY = {"protein": "protein", "ca": "ca", "p": "p", "fe": "fe", "va": "va", "b1": "b1", "b2": "b2", "b3": "b3",
            "vc": "vc", "fiber": "fiber", "potassium": "k", "energy": "energy", "sodium": "na"}

GROUPS = ("곡류", "고기·생선·달걀·콩류", "채소류", "과일류", "우유·유제품류")
GROUP_MIN = {"곡류": 30, "고기·생선·달걀·콩류": 30, "채소류": 30, "과일류": 30, "우유·유제품류": 60}
DB_GROUP = {"곡류": "곡류", "감자 및 전분류": "곡류",
            "육류": "고기·생선·달걀·콩류", "어패류 및 기타 수산물": "고기·생선·달걀·콩류", "난류": "고기·생선·달걀·콩류",
            "두류": "고기·생선·달걀·콩류", "견과 및 종실류": "고기·생선·달걀·콩류",
            "채소류": "채소류", "해조류": "채소류", "버섯류": "채소류", "과일류": "과일류",
            "우유류": "우유·유제품류", "우유 및 유제품류": "우유·유제품류"}
# 가공식품·이름 추정용 키워드 (원재료명·메뉴명)
KW_GROUP = [
    (r"(두부|순두부|유부|비지|콩물|두유|대두|검정콩|콩가루)", "고기·생선·달걀·콩류"),
    (r"(어묵|맛살|크래미|햄|베이컨|소시지|비엔나|후랑크|스팸|참치|미트볼|너겟|돈까스|돈가스|떡갈비|동그랑땡|완자|훈제)", "고기·생선·달걀·콩류"),
    (r"(고기|소고기|쇠고기|돼지|돈육|돈채|제육|불고기|갈비|닭|오리|사태|목살|장조림|너비아니|함박|육전|육포)", "고기·생선·달걀·콩류"),
    (r"(생선|고등어|삼치|꽁치|갈치|조기|동태|명태|코다리|가자미|임연수|연어|대구|멸치|새우|오징어|낙지|문어|주꾸미|조개|굴|홍합|전복|바지락|황태|북어)", "고기·생선·달걀·콩류"),
    (r"(계란|달걀|에그|메추리알|지단)", "고기·생선·달걀·콩류"),
    (r"(김치|묵은지|단무지|피클|장아찌|채소|야채|나물|시금치|배추|양배추|무$|무[^침]|가지|호박|버섯|브로콜리|당근|양파|오이|상추|깻잎|미역|다시마|톳|파래|콩나물|숙주|시래기|우거지|고구마순|연근|우엉|토란|피망|파프리카|마늘쫑|열무|얼갈이|치커리|아욱|냉이|유채|청경채|비트|곤약|감자|양상추|샐러드)", "채소류"),
    (r"(우유|치즈|요구르트|요거트|생크림|크림|라떼|밀크)", "우유·유제품류"),
    (r"(밥|죽|국수|면|떡|빵|밀가루|부침가루|튀김가루|빵가루|당면|수제비|누룽지|미음|곡|쌀|보리|귀리|옥수수|고구마|감자|카레라이스)", "곡류"),
    (r"(사과|배$|귤|오렌지|바나나|포도|딸기|키위|파인애플|복숭아|수박|참외|과일|감$|자두|망고|블루베리)", "과일류"),
]
SEASONING = re.compile(r"(간장|소금|설탕|식용유|기름|참기름|들기름|고추장|된장|식초|물엿|올리고당|청주|맛술|미림|굴소스|케첩|마요네즈|"
                       r"후추|깨|조미료|다시다|육수|뜨물|탄산수|액젓|젓갈|매실|생강|마늘|파$|대파|쪽파|고춧가루|전분|녹말|버터|소스)")


def _num(x):
    try:
        v = float(x)
        return 0.0 if v != v else v
    except (TypeError, ValueError):
        return 0.0


def kw_groups(name: str) -> list:
    out = []
    for pat, g in KW_GROUP:
        if re.search(pat, str(name or "")) and g not in out:
            out.append(g)
    return out


# ─────────────────────────── 메뉴별 미량영양소·식품군 (캐시) ───────────────────────────
def build_cache(path: str = CACHE) -> dict:
    """메뉴 풀(pool.json)의 원재료(실사용 중량)·식품코드 → 메뉴별 미량영양소·식품군 g (메뉴 코드별)"""
    from .build_pool import read_csv_any
    pool = json.load(open(os.path.join(DATA, "pool.json"), encoding="utf-8"))
    R = read_csv_any(os.path.join(DATA, "nutrient.csv"), dtype={"식품코드": str}, low_memory=False)
    R["식품코드"] = R["식품코드"].astype(str).str.strip()
    R = R.drop_duplicates("식품코드").set_index("식품코드")
    codes = {str(i)[7:] for ms in pool.values() for m in ms for i in (m.get("ingredient_ids") or {}).values()
             if str(i).startswith("Recipe_") and not str(i).startswith("Recipe_NAME:")}
    need = codes - set(R.index)
    pd_path = os.path.join(DATA, "nutrients", "통합식품영양성분_PD.csv.gz")
    PDB = pd.DataFrame()
    if need and os.path.exists(pd_path):
        PDB = read_csv_any(pd_path, dtype={"식품코드": str}, low_memory=False,
                           usecols=lambda c: c in {"식품코드", "칼슘(mg)", "철(mg)"})
        PDB["식품코드"] = PDB["식품코드"].astype(str).str.strip()
        PDB = PDB[PDB["식품코드"].isin(need)].drop_duplicates("식품코드").set_index("식품코드")
    Rm = {fc: (DB_GROUP.get(str(R.at[fc, "식품대분류명"])), {k: R.at[fc, col] for k, col in MICRO.items()}) for fc in codes & set(R.index)}
    Pm = {fc: {k: PDB.at[fc, MICRO[k]] for k in ("ca", "fe")} for fc in codes & set(PDB.index)}
    out, cover = {}, defaultdict(lambda: [0.0, 0.0])
    for cat, ms in pool.items():
        for m in ms:
            key = str(m.get("menu_code") or f"{cat}:{m['menu_name']}")
            if key in out:
                continue
            ids = m.get("ingredient_ids") or {}
            micro = {k: 0.0 for k in MICRO}
            grp = {k: 0.0 for k in GROUPS}
            wsum = 0.0
            for ing, w in (m.get("ingredients") or {}).items():
                w = _num(w)
                if w <= 0 or ing in ("물", "정수", "생수") or "절임용" in ing:
                    continue
                wsum += w
                fc = str(ids.get(ing, ""))[7:] if str(ids.get(ing, "")).startswith("Recipe_") else ""
                hitR = Rm.get(fc)
                if hitR:
                    gname, mv = hitR
                    for k, val in mv.items():
                        micro[k] += _num(val) * w / 100
                        cover[k][1] += w
                        cover[k][0] += w if pd.notna(val) else 0
                else:
                    for k in MICRO:
                        cover[k][1] += w
                    for k, val in (Pm.get(fc) or {}).items():
                        micro[k] += _num(val) * w / 100
                    gname = None if (SEASONING.search(ing) and not re.search(r"(김치|두부)", ing)) else (kw_groups(ing) or [None])[0]
                if gname:
                    grp[gname] += w
            if wsum <= 0:
                continue
            sc = (_num(m.get("weight")) or wsum) / wsum            # 실사용 중량 → 영양 계산 중량(메뉴 1인분 weight)으로 맞춤
            out[key] = {"name": m["menu_name"], "weight": round(wsum * sc, 2),
                        "micro": {k: round(x * sc, 4) for k, x in micro.items()},
                        "groups": {k: round(x * sc, 2) for k, x in grp.items() if x > 0}}
    data = {"version": VERSION, "menus": out,
            "coverage": {k: round(a / b * 100, 1) if b else None for k, (a, b) in cover.items()},
            "note": "원재료성 식품 DB 에 값이 있는 원재료 중량 비율(%) — 가공식품 원재료는 비타민 값이 없어 0"}
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False)
    return data


@lru_cache(maxsize=1)
def _cache() -> dict:
    if os.path.exists(CACHE):
        try:
            d = json.load(open(CACHE, encoding="utf-8"))
            if d.get("version") == VERSION:
                return d
        except ValueError:
            pass
    return build_cache()


@lru_cache(maxsize=1)
def _by_name() -> dict:
    return {v["name"]: v for v in _cache()["menus"].values()}


def menu_profile(m: dict | None) -> dict | None:
    """메뉴(풀·제품·죽·백김치) → {weight, micro, groups, estimated}"""
    if not m:
        return None
    menus = _cache()["menus"]
    hit = (menus.get(str(m.get("menu_code") or "")) or menus.get(f"{m.get('category')}:{m.get('menu_name')}")
           or (_by_name().get(m.get("menu_name")) if not m.get("is_product") else None))
    if hit and hit["weight"] > 0:
        return {**hit, "estimated": False}
    w = _num(m.get("weight")) or 100.0                # 원재료 정보 없음 — 이름으로 식품군 추정
    name = m.get("menu_name") or ""
    gs = kw_groups(name)
    if m.get("category") == "죽" or "죽" in name:
        gs = ["곡류"] + [g for g in gs if g != "곡류"]
        share = {g: (0.2 if g == "곡류" else 0.1) for g in gs}
    elif m.get("category") == "김치" or "김치" in name:
        share = {"채소류": 0.9}
    elif m.get("is_product") and str(m.get("category") or "") == "국":
        share = {g: 0.25 for g in gs}
    else:
        share = {g: (0.6 if i == 0 else 0.3) for i, g in enumerate(gs)}
    return {"weight": w, "micro": {k: 0.0 for k in MICRO}, "groups": {g: s * w for g, s in share.items()}, "estimated": True}


# ─────────────────────────── 계산 ───────────────────────────
def rni(sex: str | None, age) -> dict:
    from .agents.domain import kdri
    female = str(sex or "").startswith(("여", "f", "F"))
    k = kdri(female, _num(age) or 80)
    return {key: k.get(kk) for key, kk in KDRI_KEY.items() if k.get(kk)}


def mean_rni(people: list) -> dict:
    """[(성별, 나이)] → 권장섭취량 평균 (공통 식단 판정용 — 시설 평균 어르신)"""
    rs = [rni(s, a) for s, a in people] or [rni("여", 80)]
    return {k: sum(r.get(k, 0) for r in rs) / len(rs) for k in rs[0]}


def day_quality(items: list, macros: dict | None, ref: dict) -> dict:
    """items = [(메뉴 dict, 배식 g)] 하루치 · macros = 이미 계산한 하루 열량 등(없으면 메뉴 값 × 비율로) · ref = 권장섭취량
    → {nut: {...}, nar: {...}, mar, dds, groups_g, estimated_share}"""
    nut = {k: 0.0 for k in (*MACRO, *MICRO)}
    grp = {g: 0.0 for g in GROUPS}
    est_g = tot_g = 0.0
    for m, g in items:
        if not m or g <= 0:
            continue
        prof = menu_profile(m)
        mw = _num(m.get("weight")) or (prof or {}).get("weight") or 100.0
        f = g / mw
        if macros is None:
            for k in MACRO:
                nut[k] += _num(m.get(k)) * f
        if prof:
            pf = g / prof["weight"]
            for k in MICRO:
                nut[k] += prof["micro"].get(k, 0.0) * pf
            for gname, gg in prof["groups"].items():
                grp[gname] += gg * pf
            tot_g += g
            est_g += g if prof.get("estimated") else 0
    if macros is not None:
        nut.update({k: _num(macros.get(k)) for k in MACRO})
    nar = {k: min(1.0, nut[k] / ref[k]) for k in (*MAR_KEYS, *NAR_EXTRA) if ref.get(k)}
    mar = sum(nar[k] for k in MAR_KEYS if k in nar) / max(1, sum(1 for k in MAR_KEYS if k in nar))
    dds_groups = [gname for gname in GROUPS if grp[gname] >= GROUP_MIN[gname]]
    return {"nut": {k: round(v, 2) for k, v in nut.items()}, "nar": {k: round(v, 3) for k, v in nar.items()},
            "mar": round(mar, 3), "dds": len(dds_groups), "dds_groups": dds_groups,
            "groups_g": {k: round(v, 1) for k, v in grp.items()},
            "estimated_share": round(est_g / tot_g, 3) if tot_g else 0.0}


SRV_COL = {"energy": "예상열량", "protein": "예상단백질", "sodium": "예상나트륨", "carb": "예상탄수화물", "fat": "예상지방",
           "sugar": "예상당류", "sat_fat": "예상포화지방", "fiber": "예상식이섬유", "potassium": "예상칼륨"}
SLOT_CAT = {"밥": "밥", "국": "국", "주찬": "주찬", "부찬1": "부찬", "부찬2": "부찬", "김치": "김치"}


def _avg(days: list) -> dict:
    if not days:
        return {}
    n = len(days)
    return {"nut": {k: round(sum(d["nut"][k] for d in days) / n, 2) for k in days[0]["nut"]},
            "nar": {k: round(sum(d["nar"].get(k, 0) for d in days) / n, 3) for k in days[0]["nar"]},
            "mar": round(sum(d["mar"] for d in days) / n, 3), "dds": round(sum(d["dds"] for d in days) / n, 2),
            "dds_dist": {str(k): sum(1 for d in days if d["dds"] == k) for k in range(6)},
            "group_days": {g: sum(1 for d in days if g in d["dds_groups"]) for g in GROUPS}}


def assess_design(records: list, pool: dict, by_res: dict, profiles: list, meta: dict, resolve, snacks: dict | None = None) -> dict:
    """설계 결과 → 공통 식단(1인분) · 어르신별 하루 영양 품질
    resolve(칸, 메뉴명) → 메뉴 dict (풀·제품·죽·백김치)"""
    dn = lambda d: int(re.sub(r"\D", "", str(d)) or 0)
    people = [(meta.get(p.name, {}).get("sex"), meta.get(p.name, {}).get("age")) for p in profiles]
    ref_c = mean_rni(people)
    pidx = {(c, m["menu_name"]): m for c, ms in pool.items() for m in ms}
    days = defaultdict(list)
    for r in records:
        for s, c in SLOT_CAT.items():
            m = pidx.get((c, r.get(s)))
            if m:
                days[r["일차"]].append((m, _num(m.get("weight"))))
    common_days = []
    for d in sorted(days, key=dn):
        q = day_quality(days[d], None, ref_c)
        common_days.append({"day": d, **q})
    residents = {}
    for p in profiles:
        rows = by_res.get(p.name) or []
        mm = meta.get(p.name, {})
        ref = rni(mm.get("sex"), mm.get("age"))
        per_day = defaultdict(lambda: {"items": [], "mac": defaultdict(float), "n": 0})
        for x in rows:
            D = per_day[x["일차"]]
            D["n"] += 1
            for k, col in SRV_COL.items():
                D["mac"][k] += _num(x.get(col))
            for s in SLOT_CAT:
                g = _num(x.get(s))
                if g > 0:
                    D["items"].append((resolve(s, (x.get("메뉴") or {}).get(s)), g))
        for x in ((snacks or {}).get("by_resident") or {}).get(p.name, []):     # [12/3] 간식 포함
            if x.get("menu") and x["day"] in per_day:
                D = per_day[x["day"]]
                for k in SRV_COL:
                    D["mac"][k] += _num(x.get(k))
                if x.get("_item"):
                    D["items"].append((x["_item"], _num(x.get("grams"))))
        out = []
        for d in sorted(per_day, key=dn):
            D = per_day[d]
            if D["n"] < 3:
                continue
            q = day_quality(D["items"], D["mac"], ref)
            q.pop("groups_g", None)                          # 결과 크기 절약 (공통 식단에만 둠)
            q["nut"] = {k: round(v, 1) for k, v in q["nut"].items()}
            out.append({"day": d, **q})
        residents[p.name] = {"days": out, "avg": _avg(out), "ref": {k: ref.get(k) for k in (*MAR_KEYS, *NAR_EXTRA, "energy")}}
    allavg = [r["avg"] for r in residents.values() if r["avg"]]
    summary = {
        "residents": len(allavg),
        "mar": round(sum(a["mar"] for a in allavg) / len(allavg), 3) if allavg else None,
        "dds": round(sum(a["dds"] for a in allavg) / len(allavg), 2) if allavg else None,
        "nar": {k: round(sum(a["nar"].get(k, 0) for a in allavg) / len(allavg), 3) for k in (*MAR_KEYS, *NAR_EXTRA)} if allavg else {},
    }
    return {"version": VERSION, "labels": KO, "mar_keys": list(MAR_KEYS), "nar_extra": list(NAR_EXTRA), "groups": list(GROUPS),
            "group_min": GROUP_MIN, "coverage": _cache().get("coverage"),
            "common": {"days": common_days, "avg": _avg(common_days), "ref": {k: round(v, 2) for k, v in ref_c.items()},
                       "ref_label": f"시설 어르신 {len(people)}명의 KDRI 2025 권장섭취량 평균"},
            "residents": residents, "summary": summary,
            "method": "NAR = 하루 제공량 ÷ KDRI 2025 권장섭취량(1 상한) · MAR = 9개 영양소 평균 · "
                      "DDS = 5개 식품군 중 최소량(고체 30 g·우유 60 g) 이상 제공된 군 수 · 제공(배식)량 기준, 섭취율 미반영"}


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("--rebuild", action="store_true")
    a = ap.parse_args()
    d = build_cache() if a.rebuild else _cache()
    print(f"메뉴 {len(d['menus']):,}개 · DB 원재료 비율(%) {d['coverage']}")
