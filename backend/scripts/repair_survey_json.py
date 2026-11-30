# -*- coding: utf-8 -*-
"""설문 목록 필드 중 '글자 단위로 깨진' 값 찾기·복구

    python scripts/repair_survey_json.py           # 점검만 (기본) — 몇 건이 깨졌는지와 복구될 값
    python scripts/repair_survey_json.py --fix     # 복구해서 저장 (저장 전 원래 값을 백업 파일로 남김)

  원인: 설문 GET 이 JSON 문자열을 그대로 돌려줘, 화면에서 체크를 바꿀 때 문자열이 글자 단위 목록으로 펼쳐져 저장됨
        예) '["치매약", "기타"]' → ["[", "\"", "치", "매", "약", "\"", ",", " ", ... ] (+ 새로 체크한 항목)
        → routers/surveys.py 에서 GET 은 목록으로 풀어 주고, 저장 시 복구하도록 고침 (json_fields.py)
  대상: json_fields.SURVEY_LIST_FIELDS (basic_survey · satisfaction_survey · bluefood_survey 의 목록 필드)
  백업: scripts/reports/survey_json_backup_<날짜>.json  (--fix 때만. 어르신 ID 포함 — 외부 공유 금지)
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND))

from dotenv import load_dotenv                                  # noqa: E402
load_dotenv(BACKEND / ".env")

from dependencies import get_supabase                           # noqa: E402
from json_fields import SURVEY_LIST_FIELDS, encode, is_broken, repair_list  # noqa: E402


def raw_list(v):
    """DB 값 → 저장된 그대로의 목록 (복구 전). 목록이 아니면 None"""
    for _ in range(3):
        if isinstance(v, list):
            return v
        if not isinstance(v, str) or not v.strip():
            return None
        try:
            v = json.loads(v)
        except json.JSONDecodeError:
            return None
    return None


def fetch(sb, table, cols):
    rows, start, step = [], 0, 1000
    while True:
        got = sb.table(table).select(cols).range(start, start + step - 1).execute().data or []
        rows += got
        if len(got) < step:
            return rows
        start += step


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--fix", action="store_true", help="복구해서 저장 (없으면 점검만)")
    a = ap.parse_args()
    sb = get_supabase()

    found, backup = [], []
    for table, fields in SURVEY_LIST_FIELDS.items():
        try:
            rows = fetch(sb, table, "elderly_id," + ",".join(fields))
        except Exception as e:
            print(f"  [건너뜀] {table}: {e!r}"[:160])
            continue
        print(f"\n{table} ({len(rows)}행)")
        for f in fields:
            bad = []
            for r in rows:
                lst = raw_list(r.get(f))
                if lst is not None and is_broken(lst):
                    bad.append((r["elderly_id"], r.get(f), repair_list(lst)))
            print(f"  {'[!!]' if bad else '[OK]'} {f}: 깨진 값 {len(bad)}건")
            for _, _, fixed in bad[:5]:
                print(f"         복구 후 → {fixed}")
            for eid, old, fixed in bad:
                found.append((table, f, eid, old, fixed))

    print(f"\n합계: 깨진 값 {len(found)}건")
    if not found:
        return
    if not a.fix:
        print("점검만 했습니다. 복구하려면  python scripts/repair_survey_json.py --fix")
        return

    out = BACKEND / "scripts" / "reports" / f"survey_json_backup_{datetime.now():%Y%m%d_%H%M}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    json.dump([{"table": t, "field": f, "elderly_id": e, "old": o, "new": n} for t, f, e, o, n in found],
              open(out, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    print(f"백업: {out.relative_to(BACKEND)}  (어르신 ID 포함 — 외부 공유 금지)")
    ok = 0
    for t, f, e, _, fixed in found:
        sb.table(t).update({f: encode(fixed)}).eq("elderly_id", e).execute()
        ok += 1
    print(f"복구 저장 {ok}건 완료. 다시 점검: python scripts/repair_survey_json.py")


if __name__ == "__main__":
    main()
