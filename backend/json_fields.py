# -*- coding: utf-8 -*-
"""[2026-11-30] 설문 체크박스(목록) 필드의 JSON 저장·읽기 + 깨진 값 복구

  깨지는 경로 (재현)
    DB 에는 목록을 JSON 문자열로 저장한다  '["치매약", "기타"]'
    GET 이 문자열 그대로 돌려주면 화면의 CheckboxGroup 이 [...value, opt] 로 문자열을 '글자 단위'로 펼쳐
    ["[", "\"", "치", "매", "약", ... , "고혈압약"] 이 다시 저장된다 (설문을 다시 열어 체크를 바꿀 때마다).
  대응
    · GET 에서 decode_row 로 목록으로 풀어 돌려준다 (화면이 문자열을 받지 않게)
    · POST·분석 코드는 repair_list 로 글자 단위 앞부분을 다시 합쳐 원래 목록을 복구한다
"""
from __future__ import annotations

import json

SURVEY_LIST_FIELDS = {
    "basic_survey": ("diseases", "medications"),
    "satisfaction_survey": ("preferred_food_groups", "preferred_cooking_methods", "bluefood_preferences",
                            "desired_cooking_types", "desired_seafood_types"),
    "bluefood_survey": ("selected_ingredients", "selected_menus"),
}


def repair_list(v):
    """글자 단위로 쪼개진 앞부분(['[', '"', '치', …])을 합쳐 JSON 으로 다시 읽고, 뒤에 붙은 정상 항목과 합친다.
    여러 번 깨진 경우를 위해 재귀. 깨지지 않은 목록은 그대로 돌려준다."""
    if not isinstance(v, list):
        return v
    i = 0
    while i < len(v) and isinstance(v[i], str) and len(v[i]) <= 1:
        i += 1
    if i < 2:
        return v
    try:
        base = json.loads("".join(v[:i]))
    except (json.JSONDecodeError, TypeError):
        return v
    if not isinstance(base, list):
        return v
    out = []
    for x in repair_list(base) + list(v[i:]):
        if x not in out:
            out.append(x)
    return out


def is_broken(v) -> bool:
    return isinstance(v, list) and repair_list(v) != v


def decode(v):
    """목록 · JSON 문자열 · 한 번 더 감싼 JSON → 복구된 목록 (목록이 아니면 원래 값)"""
    for _ in range(3):
        if isinstance(v, list):
            return repair_list(v)
        if not isinstance(v, str) or not v.strip().startswith(("[", '"')):
            return v
        try:
            v = json.loads(v)
        except json.JSONDecodeError:
            return v
    return v


def decode_row(row: dict | None, fields) -> dict | None:
    if not row:
        return row
    for f in fields:
        if f in row:
            row[f] = decode(row[f])
    return row


def encode(v):
    """저장용: 목록(또는 JSON 문자열)을 복구한 뒤 JSON 문자열로"""
    v = decode(v)
    return json.dumps(v, ensure_ascii=False) if isinstance(v, list) else v
