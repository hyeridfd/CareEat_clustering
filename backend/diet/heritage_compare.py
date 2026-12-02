# -*- coding: utf-8 -*-
"""[2026-12-02] 헤리티지 요양원 제공 식단 vs Care-Eat (공통·개별) — 전체 영양성분 · NAR/MAR · DDS 비교 계산
  화면(POST /care/diet/runs/{id}/heritage-compare)과 연구용 스크립트(scripts/heritage_quality_compare.py)가 같이 쓴다.
  방법·한계는 scripts/heritage_quality_compare.py 머리말 참고. 이름은 식별번호↔어르신 연결에만 쓰고 결과에 넣지 않는다.
"""
from __future__ import annotations

import json
import random
import re
from collections import defaultdict

import numpy as np
import pandas as pd

from . import nutrition_quality as Q

COLS = {"energy": "에너지(kcal)", "carb": "탄수화물(g)", "protein": "단백질(g)", "fat": "지방(g)", "sat_fat": "포화지방산(g)",
        "sugar": "당류(g)", "fiber": "식이섬유(g)", "sodium": "나트륨(mg)", "potassium": "칼륨(mg)", **Q.MICRO}
SHARE = {"밥": 0.45, "죽": 0.15, "국": 0.15, "주찬": 0.5, "부찬": 0.6, "김치": 0.9}
ARMS = ["A 헤리티지", "B Care-Eat 공통", "C Care-Eat 개별"]


# ─────────────────────────── A 헤리티지 ───────────────────────────
def read_heritage(path) -> pd.DataFrame:
    """경로 또는 파일 객체(BytesIO)"""
    xl = pd.ExcelFile(path)
    for sh in (["어르신별_메뉴별"] if "어르신별_메뉴별" in xl.sheet_names else []) + xl.sheet_names:
        df = xl.parse(sh)
        if {"식별번호", "배식량_g", "섭취량_g", "메뉴명"} <= set(df.columns):
            print(f"헤리티지 엑셀: 시트 '{sh}' · {len(df):,}행")
            return df
    raise SystemExit("식별번호·배식량_g·섭취량_g·메뉴명 열이 있는 시트를 찾지 못했습니다")


def slot_kind(gubun: str, name: str) -> str:
    g = str(gubun)
    if g.startswith("밥"):
        return "죽" if "죽" in str(name) else "밥"
    if g.startswith("국"):
        return "국"
    if g.startswith("김치"):
        return "김치"
    if g.startswith("주찬"):
        return "주찬"
    return "부찬"


def group_map(df: pd.DataFrame, override: str | None) -> pd.DataFrame:
    rows = []
    for (gubun, name, fd), _ in df.groupby(["구분", "메뉴명", "식약처 식품명"], dropna=False):
        kind = slot_kind(gubun, name)
        gs = Q.kw_groups(f"{name} {fd if isinstance(fd, str) else ''}")
        if kind in ("밥", "죽"):
            gs = ["곡류"] + [g for g in gs if g != "곡류"]
        if kind == "김치":
            gs = ["채소류"]
        base = SHARE[kind]
        sh = {g: (base if i == 0 else base / 2) for i, g in enumerate(gs)}
        rows.append({"구분": gubun, "메뉴명": name, "식약처 식품명": fd, "칸": kind, **{g: sh.get(g, 0.0) for g in Q.GROUPS},
                     "방법": "키워드 추정"})
    M = pd.DataFrame(rows)
    if override:
        O = pd.read_excel(override)
        O = O.drop_duplicates("메뉴명").set_index("메뉴명")        # 메뉴명 기준 (같은 메뉴명은 같은 비율)
        for i, r in M.iterrows():
            if r["메뉴명"] in O.index:
                for g in Q.GROUPS:
                    if g in O.columns and pd.notna(O.at[r["메뉴명"], g]):
                        M.at[i, g] = float(O.at[r["메뉴명"], g])
                M.at[i, "방법"] = "직접 지정(--group-map)"
    return M


def heritage_days(df: pd.DataFrame, gmap: pd.DataFrame) -> tuple[pd.DataFrame, dict]:
    eat = pd.to_numeric(df["섭취량_g"], errors="coerce").fillna(0)
    srv = pd.to_numeric(df["배식량_g"], errors="coerce").fillna(0)
    cols = [c for c in COLS.values() if c in df.columns]
    vals = df[cols].apply(pd.to_numeric, errors="coerce")
    missing = {k: round(float(vals[c].isna().mean() * 100), 1) for k, c in COLS.items() if c in vals}
    ok = eat > 0
    per_g = vals[ok].div(eat[ok], axis=0).groupby(df.loc[ok, "식약처 식품명"]).median()
    out = vals.copy()
    out[ok] = vals[ok].mul(srv[ok] / eat[ok], axis=0)
    zero = ~ok & (srv > 0)
    if zero.any():
        out[zero] = per_g.reindex(df.loc[zero, "식약처 식품명"]).set_index(df.index[zero]).mul(srv[zero], axis=0)
    out = out.fillna(0)
    inv = {c: k for k, c in COLS.items()}
    out.columns = [inv[c] for c in out.columns]
    key = ["구분", "메뉴명", "식약처 식품명"]
    share = df[key].merge(gmap[key + list(Q.GROUPS)], on=key, how="left").fillna(0)
    share.index = df.index
    for gname in Q.GROUPS:
        out[gname] = srv * share[gname]
    out["hid"], out["day"] = df["식별번호"], df["일차"]
    d = out.groupby(["hid", "day"]).sum(numeric_only=True).reset_index()
    return d, missing


# ─────────────────────────── C·B Care-Eat ───────────────────────────
def careeat_quality(result: dict) -> dict:
    """설계 결과 → nutrition_quality (없으면 지금 계산)"""
    q = result.get("nutrition_quality")
    if q and q.get("residents"):
        return q
    from types import SimpleNamespace
    from .pipeline import POOL_JSON
    pool = json.load(open(POOL_JSON, encoding="utf-8"))
    pidx = {(c, m["menu_name"]): m for c, ms in pool.items() for m in ms}
    from . import substitute_agent as SA
    from .extra_recipes import load_extra_recipes
    prods = {p["menu_name"]: p for lst in SA.load_products().values() for p in lst}
    prods.update({m["menu_name"]: m for ms in load_extra_recipes().values() for m in ms})
    resolve = lambda s, nm: pidx.get(({"부찬1": "부찬", "부찬2": "부찬"}.get(s, s), nm)) or prods.get(nm)
    meta = {r["elderly_id"]: r for r in result.get("residents") or []}
    profiles = [SimpleNamespace(name=e) for e in result.get("servings", {})]
    return Q.assess_design(result["menu"], pool, result["servings"], profiles, meta, resolve)


def nar_of(nut: dict, ref: dict) -> dict:
    nar = {k: min(1.0, nut.get(k, 0) / ref[k]) for k in (*Q.MAR_KEYS, *Q.NAR_EXTRA) if ref.get(k)}
    mar = float(np.mean([nar[k] for k in Q.MAR_KEYS if k in nar])) if nar else None
    return nar, mar


def analyze(H, n_days_h, result, hid2eid, a):
    q = careeat_quality(result)
    meta = {r["elderly_id"]: r for r in result.get("residents") or []}
    hid2eid = {h: e for h, e in hid2eid.items() if e in q["residents"] and q["residents"][e]["days"]}
    dn = lambda d: int(re.sub(r"\D", "", str(d)) or 0)
    all_days = sorted({dn(d["day"]) for r in q["residents"].values() for d in r["days"]})
    days = all_days if a.all_days else sorted(random.Random(a.seed).sample(all_days, min(n_days_h, len(all_days))))
    print(f"비교 {len(hid2eid)}명 · Care-Eat {'28일 전체' if a.all_days else f'{len(days)}일 {days}'}")

    det = []
    common = {dn(d["day"]): d for d in q["common"]["days"]}
    for h, e in hid2eid.items():
        m = meta.get(e, {})
        ref = Q.rni(m.get("sex"), m.get("age"))
        for _, r in H[H["hid"] == h].iterrows():
            nut = {k: float(r.get(k, 0)) for k in COLS}
            nar, mar = nar_of(nut, ref)
            grp = [g for g in Q.GROUPS if r.get(g, 0) >= Q.GROUP_MIN[g]]
            det.append({"hid": h, "arm": ARMS[0], "day": int(r["day"]), **nut, **{f"NAR_{k}": v for k, v in nar.items()},
                        "MAR": mar, "DDS": len(grp), "DDS 식품군": ", ".join(grp)})
        for d in q["residents"][e]["days"]:
            if dn(d["day"]) not in days:
                continue
            nar, mar = nar_of(d["nut"], ref)
            det.append({"hid": h, "arm": ARMS[2], "day": dn(d["day"]), **{k: d["nut"].get(k) for k in COLS},
                        **{f"NAR_{k}": v for k, v in nar.items()}, "MAR": mar, "DDS": d["dds"], "DDS 식품군": ", ".join(d["dds_groups"])})
            c = common.get(dn(d["day"]))
            if c:
                nar, mar = nar_of(c["nut"], ref)
                det.append({"hid": h, "arm": ARMS[1], "day": dn(d["day"]), **{k: c["nut"].get(k) for k in COLS},
                            **{f"NAR_{k}": v for k, v in nar.items()}, "MAR": mar, "DDS": c["dds"], "DDS 식품군": ", ".join(c["dds_groups"])})
    D = pd.DataFrame(det)
    if D.empty:
        raise SystemExit("비교할 자료가 없습니다 (연결된 어르신 0명)")
    met = ["MAR", "DDS", *[f"NAR_{k}" for k in (*Q.MAR_KEYS, *Q.NAR_EXTRA)], *COLS]
    per = D.groupby(["hid", "arm"])[met].mean().reset_index()

    from scipy.stats import wilcoxon
    summ, tests = [], []
    for arm in ARMS:
        g = per[per["arm"] == arm]
        summ.append({"식단": arm, "어르신": len(g), **{f"{k}": f"{g[k].mean():.2f} ± {g[k].std():.2f}" for k in met}})
    W = per.pivot(index="hid", columns="arm", values=met)
    for k in met:
        for arm in ARMS[1:]:
            try:
                pair = W[k][[arm, ARMS[0]]].dropna()
                diff = pair[arm] - pair[ARMS[0]]
                p = float(wilcoxon(pair[arm], pair[ARMS[0]], zero_method="zsplit").pvalue) if (diff != 0).any() else 1.0
            except (KeyError, ValueError):
                continue
            tests.append({"지표": k, "비교": f"{arm[:1]} − A", "어르신": len(pair), "A 중앙값": round(pair[ARMS[0]].median(), 3),
                          "비교 식단 중앙값": round(pair[arm].median(), 3), "차이 중앙값": round(diff.median(), 3),
                          "p (Wilcoxon)": float(f"{p:.3g}")})
    T = pd.DataFrame(tests)
    return summ, T, per, D, q, days, met




def link_names(sb, home_id, names: pd.DataFrame | None) -> tuple[dict, list]:
    """엑셀 (식별번호, 이름) → {식별번호: elderly_id} — 같은 요양원에서 이름이 하나만 맞을 때만"""
    from care.data import fetch_all
    residents = fetch_all(sb, "elderly_residents", eq={"nursing_home_id": home_id})
    by_name = defaultdict(list)
    for r in residents:
        by_name[str(r.get("name") or r.get("elderly_name") or "").strip()].append(r["id"])
    hid2eid, miss = {}, []
    if names is None:
        return hid2eid, miss
    for _, r in names.iterrows():
        c = by_name.get(str(r["이름"]).strip()) or []
        if len(c) == 1:
            hid2eid[r["식별번호"]] = c[0]
        else:
            miss.append(r["식별번호"])
    return hid2eid, miss


def payload(per: pd.DataFrame, T: pd.DataFrame, days, n_days_h: int, missing: dict, q: dict, hid2eid: dict,
            unlinked: list, all_days: bool, seed: int, gmap: pd.DataFrame) -> dict:
    """화면용 결과 (숫자) — 식별번호·elderly_id 만"""
    met = [c for c in per.columns if c not in ("hid", "arm")]
    fin = lambda x: None if x is None or not np.isfinite(x) else round(float(x), 4)
    summary = {arm: {k: {"mean": fin(g[k].mean()), "sd": fin(g[k].std())} for k in met}
               for arm, g in per.groupby("arm")}
    summary = {arm: {**v, "n": int((per["arm"] == arm).sum())} for arm, v in summary.items()}
    T = T.astype(object).where(pd.notna(T), None)
    res = []
    for h, g in per.groupby("hid"):
        row = {"hid": h, "elderly_id": hid2eid.get(h)}
        for _, r in g.iterrows():
            row[r["arm"][:1]] = {k: (None if pd.isna(r[k]) else round(float(r[k]), 3))
                                 for k in ("MAR", "DDS", "energy", "protein", "sodium", "fiber")}
        res.append(row)
    return {"version": "2026-12-02", "arms": ARMS, "summary": summary,
            "tests": T.to_dict("records"),
            "residents": res, "labels": Q.KO, "mar_keys": list(Q.MAR_KEYS), "nar_extra": list(Q.NAR_EXTRA),
            "linked": len(hid2eid), "unlinked": unlinked, "heritage_days": n_days_h,
            "careeat_days": "28일 전체" if all_days else [int(d) for d in days], "seed": seed,
            "missing_heritage_pct": missing, "coverage_careeat_pct": q.get("coverage"),
            "group_map": gmap.astype(object).where(pd.notna(gmap), None).to_dict("records"),
            "note": "제공(배식)량 기준 · 헤리티지는 식약처 음식 DB(엑셀 값), Care-Eat 은 레시피 원재료 × 식품 DB(가공식품 비타민·고령친화식품 미량영양소 0) — "
                    "DB 가 달라 미량영양소 비교는 잠정 · 헤리티지 DDS 는 메뉴명 키워드 추정"}
