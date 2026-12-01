# -*- coding: utf-8 -*-
"""[2026-12-01] 식약처 고령친화우수식품 지정 목록 → 대체찬 제품표(diet/data/products.json)

    python scripts/build_senior_products.py --list "고령친화우수식품.xlsx" --db "통합식품영양성분정보_가공식품.csv"

  ① 지정 목록(157종)을 식약처 '전국통합식품영양성분정보(가공식품)'와 제품명으로 연결
       정규화한 이름이 같으면 연결(같은 업체 행 우선, 가장 최근 생성일) → 없으면 같은 업체 안에서 유사도 0.8 이상
  ② 영양성분: 연결되면 DB 값(영양성분함량기준량 100g/100ml 당). 안 되면 지정 목록 값(100g 당으로 가정, 숫자만)
       지정 목록은 일부 제품이 포장 전체 기준으로 적혀 있어(예: 710 kcal·나트륨 2,280 mg) DB 값을 우선한다
  ③ 칸 분류(이름·식품유형 키워드): 국 · 주찬 · 부찬 → 대체찬 / 죽 · 밥(한 그릇) · 간식 · 식재료 → 대체찬 아님
  ④ 1인분: 칸 기준량(주찬·부찬 60 g, 국 150 g, 죽 200 g — 사랑과선행 '300 g = 5인분'과 같은 기준)
       포장 인분 = 식품중량 ÷ 1인분(내림, 최소 1). 포장이 1인분보다 작으면 포장 전체가 1인분
  ⑤ 가격: 지정 목록 '제품가격'의 숫자(포장 가격). 숫자가 없으면(B2B 시설납품가 등) 비움 → 비교 실험은 칸별 중앙값으로 추정
  결과: diet/data/products.json (기존 파일은 products_backup_<날짜>.json 으로 보관)
        scripts/reports/고령친화우수식품_매칭_<날짜>.xlsx (검토용)
"""
from __future__ import annotations

import argparse
import difflib
import json
import os
import re
import shutil
from datetime import date

import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
BACKEND = os.path.dirname(HERE)
DATA = os.path.join(BACKEND, "diet", "data")

SERVING = {"주찬": 60, "부찬": 60, "국": 150, "죽": 200, "밥(한 그릇)": 250, "간식": 150}
NUT_DB = {"energy": "에너지(kcal)", "carb": "탄수화물(g)", "protein": "단백질(g)", "fat": "지방(g)", "sat_fat": "포화지방산(g)",
          "sugar": "당류(g)", "sodium": "나트륨(mg)", "potassium": "칼륨(mg)", "fiber": "식이섬유(g)", "trans_fat": "트랜스지방산(g)"}
NUT_LIST = {"energy": "열량", "carb": "탄수화물", "protein": "단백질", "fat": "지방", "sat_fat": "포화지방", "sugar": "당류",
            "sodium": "나트륨", "potassium": "칼륨", "fiber": "식이섬유", "trans_fat": "트랜스지방"}


def norm(x) -> str:
    x = re.sub(r"-[^-]*(식품|푸드)$", "", str(x))                      # '…-㈜한상가득식품' 같은 업체 꼬리 제거
    return re.sub(r"[\s()\[\]\-_/·,.+㈜]|주식회사|\(주\)", "", x).lower()


def comp(x) -> list:
    x = re.sub(r"㈜|\(주\)|주식회사|\s|제조사|판매사", "", str(x))
    return [c[:4] for c in x.split("/") if c]


def num(v):
    m = re.search(r"-?\d[\d,]*\.?\d*", str(v)) if v is not None else None
    if not m or str(v).strip() in ("-", "nan"):
        return None
    try:
        return float(m.group(0).replace(",", ""))
    except ValueError:
        return None


def grams(v):
    m = re.search(r"(\d[\d,]*\.?\d*)\s*(kg|g|ml|l)", str(v).lower())
    if not m:
        return None
    x = float(m.group(1).replace(",", ""))
    return x * 1000 if m.group(2) in ("kg", "l") else x


def slot_of(name: str, ftype: str) -> str:
    n = name.replace(" ", "")
    if re.search(r"고명용|지단|지단채", n):
        return "식재료"
    if re.search(r"쉐이크|팥물|소이밀|마시는", n):
        return "간식"
    if re.search(r"죽|미음|프리믹스", n):
        return "죽"
    if re.search(r"밥$|찰밥|연잎밥|영양밥|비빔밥|솥밥|덮밥소스|카레|그라탕", n):
        return "밥(한 그릇)"
    if re.search(r"국$|탕|청국장|재첩국|콩국물|국물", n) and "탕수" not in n:
        return "국"
    if re.search(r"계란|달걀|오믈렛|메추리|에그|만두|동그랑땡|야채볶음", n):
        return "부찬"
    return "주찬"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--list", required=True, help="고령친화우수식품 지정 목록 xlsx")
    ap.add_argument("--db", required=True, help="통합식품영양성분정보(가공식품) csv")
    ap.add_argument("--keep-old", default=os.path.join(DATA, "products.json"), help="기존 제품표 (같은 이름이면 1인분·가격 참고)")
    a = ap.parse_args()

    s = pd.read_excel(a.list)
    db = pd.read_csv(a.db, encoding="utf-8-sig", low_memory=False)
    db["식품명"] = db["식품명"].astype(str).str.replace("﻿", "").str.strip()
    db["_n"] = db["식품명"].map(norm)
    db["_co"] = (db["제조사명"].astype(str) + "|" + db["유통업체명"].astype(str)).str.replace(" ", "")
    by_name = db.groupby("_n").indices
    old = {x["name"]: x for x in json.load(open(a.keep_old, encoding="utf-8"))} if os.path.exists(a.keep_old) else {}

    out, review = [], []
    for _, r in s.iterrows():
        name = str(r["지정제품명"]).strip()
        n, keys = norm(name), comp(r["업체명"])
        cand, how = list(by_name.get(n, [])), "이름 일치"
        if not cand:
            sub = db[db["_co"].apply(lambda x: any(k in x for k in keys))]
            best = difflib.get_close_matches(n, sub["_n"].tolist(), n=1, cutoff=0.8)
            if best:
                cand, how = [db.index.get_loc(i) for i in sub.index[sub["_n"] == best[0]]], f"유사 이름({best[0]})"
        row = None
        if cand:
            sub = db.iloc[cand]
            pref = sub[sub["_co"].apply(lambda x: any(k in x for k in keys))]
            row = (pref if len(pref) else sub).sort_values("데이터생성일자").iloc[-1]
            if not len(pref):
                how += " · 업체 다름"
        else:
            how = "연결 안 됨"
        slot = slot_of(name, str(r["식품유형"]))
        if row is not None and str(row["영양성분함량기준량"]).strip() in ("100g", "100ml", "100mL"):
            per100 = {k: (None if pd.isna(row[c]) else float(row[c])) for k, c in NUT_DB.items()}
            nut_src = "식약처 DB (100g)"
        else:
            per100 = {k: num(r.get(c)) for k, c in NUT_LIST.items()}
            nut_src = "지정 목록 (100g 가정)"
            unit_txt = any(re.search(r"kcal|kal|mg", str(r.get(c)), re.I) for c in ("열량", "나트륨"))
            if (per100.get("energy") or 0) > 600 or (per100.get("sodium") or 0) > 1500 or unit_txt:
                nut_src += " · ⚠ 포장 기준 의심"                          # 포장 전체·1회 기준으로 보이는 값
        pack_g = grams(row["식품중량"]) if row is not None else None
        serv_g = SERVING.get(slot, 100)
        if name in old and old[name].get("grams"):                         # 기존 확인값(사랑과선행) 우선
            serv_g = old[name]["grams"]
        pack_est = False
        if not pack_g:                                                    # 내용량을 모르면 5인분 포장으로 가정 (사랑과선행 기준)
            pack_g, pack_est = serv_g * 5, True
        n_serv = max(1, int(pack_g // serv_g))
        serv_g = round(pack_g / n_serv, 1)                                # 포장을 남김없이 나누는 1인분
        price = num(r.get("제품가격"))
        if price is not None and price < 300:                               # '1팩' 같은 숫자 오인 방지
            price = None
        req = ["energy", "protein", "fat", "sat_fat", "sugar", "sodium"]
        miss = [NUT_LIST[k] for k in req if per100.get(k) is None]
        usable = slot in ("국", "주찬", "부찬") and not miss and "포장 기준 의심" not in nut_src
        out.append({"name": name, "maker": str(r["업체명"]), "stage": str(r["규격단계"]), "slot": slot, "grams": serv_g,
                    "cook": None, "per100": per100, "pack_g": pack_g, "pack_estimated": pack_est, "servings_per_pack": n_serv, "pack_price": price,
                    "price_note": str(r.get("제품가격")) if pd.notna(r.get("제품가격")) else None,
                    "designation_no": str(r["지정번호"]), "food_type": str(r["식품유형"]), "match": how, "nutrient_source": nut_src,
                    "db_food_code": None if row is None else str(row["식품코드"])})
        review.append({"제품명": name, "업체": r["업체명"], "규격단계": r["규격단계"], "칸": slot, "대체찬 사용": "사용" if usable else "제외",
                       "제외 사유": ("대체 칸 아님" if slot not in ("국", "주찬", "부찬") else "") + (" 필수값 없음: " + "·".join(miss) if miss else "")
                       + (" 포장 기준 의심" if "포장 기준 의심" in nut_src else ""),
                       "DB 연결": how, "DB 제품명": None if row is None else row["식품명"], "식품중량(g)": pack_g, "내용량 추정": "추정(5인분 가정)" if pack_est else "", "1인분(g)": serv_g,
                       "포장 인분": n_serv, "포장가(원)": price, "1인분 가격(부가세 포함)": round(price * 1.1 / n_serv) if price and n_serv else None,
                       "영양 출처": nut_src, **{f"{NUT_LIST[k]}/100g": per100.get(k) for k in NUT_LIST}})
    bak = os.path.join(DATA, f"products_backup_{date.today():%Y%m%d}.json")
    if os.path.exists(a.keep_old) and not os.path.exists(bak):
        shutil.copy(a.keep_old, bak)
    json.dump(out, open(os.path.join(DATA, "products.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    R = pd.DataFrame(review)
    os.makedirs(os.path.join(HERE, "reports"), exist_ok=True)
    rp = os.path.join(HERE, "reports", f"고령친화우수식품_매칭_{date.today():%Y%m%d}.xlsx")
    R.to_excel(rp, index=False)
    print(R["칸"].value_counts().to_string())
    print(R.groupby("칸")["대체찬 사용"].value_counts().to_string())
    print(R["DB 연결"].str.split(" ").str[0].value_counts().to_string())
    print(f"저장: diet/data/products.json · {rp}")


if __name__ == "__main__":
    main()
