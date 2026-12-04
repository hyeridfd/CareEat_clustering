# -*- coding: utf-8 -*-
"""[2026-12-03] 레시피·영양 DB 교체 후 — 메뉴 풀(pool.json)·영양 품질표를 다시 만들고 교체 전후를 비교한 엑셀

    cd backend
    python scripts/pool_rebuild_report.py                 # 지금 pool.json 백업 → 다시 만들기 → 비교
    python scripts/pool_rebuild_report.py --dry-run       # 다시 만들지 않고 지금 pool_coverage.csv 요약만

  순서: ① diet/data/pool.json → pool_backup_<날짜시각>.json 백업
        ② diet.build_pool.rebuild (data/recipes_v1.csv · data/nutrient.csv · data/nutrients/*.csv(.gz))
        ③ diet.nutrition_quality.build_cache (미량영양소·식품군 표 — 자동으로 다시 만들어지지 않는 표)
        ④ 비교 엑셀 scripts/reports/메뉴풀_교체비교_<날짜>.xlsx
             칸별 메뉴 수 · 빠진 메뉴 · 새 메뉴 · 영양값이 10% 넘게 바뀐 메뉴 · 풀에서 빠진 이유(제외사유)·연결 안 된 재료 상위
  되돌리기: pool_backup_*.json 을 pool.json 으로 복사 (pool.json.sig 는 지우면 다음 설계 때 다시 확인)
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
from collections import Counter
from datetime import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
BACKEND = os.path.dirname(HERE)
sys.path.insert(0, BACKEND)
os.chdir(BACKEND)

import pandas as pd  # noqa: E402

DATA = os.path.join(BACKEND, "diet", "data")
POOL = os.path.join(DATA, "pool.json")
KEYS = ("energy", "protein", "fat", "carb", "sodium", "sugar", "sat_fat", "fiber", "potassium")


def flat(pool: dict) -> dict:
    return {(c, m["menu_name"]): m for c, ms in pool.items() for m in ms}


def main():
    ap = argparse.ArgumentParser(description="DB 교체 후 메뉴 풀 다시 만들기 + 전후 비교")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--out", default=None)
    a = ap.parse_args()
    stamp = datetime.now().strftime("%Y%m%d_%H%M")
    old = json.load(open(POOL, encoding="utf-8")) if os.path.exists(POOL) else {}
    if not a.dry_run:
        if old:
            bak = os.path.join(DATA, f"pool_backup_{stamp}.json")
            shutil.copy2(POOL, bak)
            print(f"백업: {bak}")
        from diet import build_pool as BP
        BP.rebuild(out=POOL, paths=BP.default_paths(), verbose=True)
        from diet import nutrition_quality as NQ
        NQ._cache.cache_clear()
        d = NQ.build_cache()
        print(f"영양 품질표: 메뉴 {len(d['menus']):,}개 · 원재료 DB 비율(%) {d['coverage']}")
    new = json.load(open(POOL, encoding="utf-8"))
    A, B = flat(old), flat(new)
    cats = sorted(set(old) | set(new))
    counts = pd.DataFrame([{"칸": c, "교체 전": len(old.get(c, [])), "교체 후": len(new.get(c, [])),
                            "차이": len(new.get(c, [])) - len(old.get(c, []))} for c in cats])
    gone = pd.DataFrame([{"칸": c, "메뉴": n, "열량": round(m.get("energy") or 0)} for (c, n), m in A.items() if (c, n) not in B])
    added = pd.DataFrame([{"칸": c, "메뉴": n, "열량": round(m.get("energy") or 0)} for (c, n), m in B.items() if (c, n) not in A])
    changed = []
    for k in set(A) & set(B):
        a_, b_ = A[k], B[k]
        diff = {x: (a_.get(x) or 0, b_.get(x) or 0) for x in KEYS}
        big = [x for x, (u, v) in diff.items() if max(abs(u), abs(v)) > 0 and abs(v - u) / max(abs(u), 1e-9) > 0.10]
        if big:
            changed.append({"칸": k[0], "메뉴": k[1], "바뀐 영양소": ", ".join(big),
                            **{f"{x} 전": round(diff[x][0], 1) for x in big[:3]}, **{f"{x} 후": round(diff[x][1], 1) for x in big[:3]}})
    changed = pd.DataFrame(changed)
    cov_path = os.path.join(DATA, "pool_coverage.csv")
    why = unmatched = pd.DataFrame()
    if os.path.exists(cov_path):
        cov = pd.read_csv(cov_path, encoding="utf-8-sig")
        why = cov[cov["풀포함"] != True]["제외사유"].fillna("(사유 없음)").value_counts().rename_axis("제외 사유").reset_index(name="메뉴 수")  # noqa: E712
        cnt = Counter()
        for col in ("미매칭재료", "DB없음재료"):
            for v in cov[col].dropna().astype(str):
                for x in v.replace(";", ",").split(","):
                    if x.strip():
                        cnt[(col, x.strip())] += 1
        unmatched = pd.DataFrame([{"구분": c, "재료": x, "메뉴 수": n} for (c, x), n in cnt.most_common(200)])
    out = a.out or os.path.join(HERE, "reports", f"메뉴풀_교체비교_{stamp}.xlsx")
    os.makedirs(os.path.dirname(out), exist_ok=True)
    with pd.ExcelWriter(out, engine="openpyxl") as xw:
        counts.to_excel(xw, sheet_name="칸별_메뉴수", index=False)
        gone.to_excel(xw, sheet_name="빠진_메뉴", index=False)
        added.to_excel(xw, sheet_name="새_메뉴", index=False)
        changed.to_excel(xw, sheet_name="영양값_10%이상_변경", index=False)
        why.to_excel(xw, sheet_name="풀_제외_사유", index=False)
        unmatched.to_excel(xw, sheet_name="연결안된_재료_상위", index=False)
    print("\n" + counts.to_string(index=False))
    print(f"빠진 메뉴 {len(gone):,} · 새 메뉴 {len(added):,} · 영양값 10% 이상 변경 {len(changed):,}")
    print(f"저장: {out}")


if __name__ == "__main__":
    main()
