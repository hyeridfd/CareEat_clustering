# -*- coding: utf-8 -*-
"""
근거 문헌 검색 (RAG)

  솔루션 생성 흐름에서의 위치
    care_rules  →  어떤 조치를 할지 (범위를 정한다)
    retrieval   →  그 조치의 근거 문단을 지침에서 찾아온다 (문구를 뒷받침한다)
    LLM         →  후보 조치 안에서 개인화하고, 지침 문단을 인용한다

  검색이 조치를 만들어내지 않는다. 가드레일(후보 rule_id 제한)은 그대로 유지된다.
  ※ 검색 질의에는 이름·ID 등 식별정보를 넣지 않는다.
"""
from __future__ import annotations

import logging
import os
import re

import httpx

log = logging.getLogger("uvicorn.error")

EMBED_MODEL = os.getenv("EMBED_MODEL", "text-embedding-3-small")   # 1536차원
EMBED_DIM = 1536
TIMEOUT = float(os.getenv("EMBED_TIMEOUT", "30"))

MAX_QUERIES = int(os.getenv("RAG_QUERIES", "5"))        # 질의 수 (임베딩 1회에 묶어 보낸다)
PER_QUERY = int(os.getenv("RAG_PER_QUERY", "2"))        # 질의당 문단 수
MAX_SNIPPETS = int(os.getenv("RAG_SNIPPETS", "6"))      # 프롬프트에 넣을 문단 총수
SNIPPET_CHARS = int(os.getenv("RAG_SNIPPET_CHARS", "700"))     # [2026-11-30] 420→700: 청크 상한과 같게
# [2026-11-30] 의미 검색에서 뺄 문헌 (diet/agents/rag.py 와 같은 이유 — e약은요 제품은 복용약과 맞을 때만)
SEARCH_EXCLUDE = {s.strip() for s in os.getenv("RAG_SEARCH_EXCLUDE", "MFDS_EASY").split(",") if s.strip()}
PINNED_CHARS = int(os.getenv("RAG_PINNED_CHARS", "800"))   # 규칙에 고정 연결한 조항은 숫자·방법이 잘리지 않게 길게
MIN_SIM = float(os.getenv("RAG_MIN_SIM", "0.33"))       # 절대 하한

# 상대 하한 — 한 질의 안에서 1등 대비 이 비율 아래는 버린다.
# 문단에 영문 권고문과 한국어 요지가 섞여 있어 유사도 절대값이 낮게 눌리므로,
# 절대 하한만으로는 잡음을 못 거른다. 1등과의 거리로 한 번 더 자른다.
REL_CUT = float(os.getenv("RAG_REL_CUT", "0.93"))


def enabled() -> bool:
    return os.getenv("RAG_ENABLED", "1") not in ("0", "false", "False", "")


# ─────────────────────────── 임베딩 ───────────────────────────

def _openai_key():
    from .solution import _key          # .env 재읽기 로직을 공유한다
    return _key("OPENAI_API_KEY")


def embed(texts: list[str]) -> list[list[float]]:
    """문장 목록 → 임베딩 벡터 목록 (한 번의 호출로 묶어 보낸다)."""
    key = _openai_key()
    if not key:
        raise RuntimeError("OPENAI_API_KEY 미설정 — 임베딩을 만들 수 없습니다.")
    r = httpx.post("https://api.openai.com/v1/embeddings",
                   headers={"Authorization": f"Bearer {key}"},
                   json={"model": os.getenv("EMBED_MODEL", EMBED_MODEL), "input": texts},
                   timeout=TIMEOUT)
    r.raise_for_status()
    data = sorted(r.json()["data"], key=lambda d: d["index"])
    return [d["embedding"] for d in data]


# ─────────────────────────── 질의 만들기 ───────────────────────────

DX_QUERY = [
    (("당뇨", "diabet"), "당뇨 의학영양요법 식이섬유 가당음료 단백질 제한 혈당"),
    (("고혈압", "혈압"), "고혈압 소금 섭취 제한 저염 조리 칼륨 채소 과일 DASH"),
    (("신장", "콩팥", "투석"), "노인 만성콩팥병 단백질 칼륨 인 조절 식사"),
    (("치매", "인지"), "치매 어르신 식사 거부 식사 돕기 환경 조성"),
    (("빈혈",), "노인 빈혈 철분 섭취 식품"),
    (("골다공증", "골절"), "노인 골다공증 칼슘 비타민D 섭취"),
    (("변비",), "노인 변비 식이섬유 수분 섭취"),
    (("연하", "삼킴", "흡인"), "연하곤란 노인 점도 조절 식사 형태 안전한 식사 자세"),
    (("욕창",), "욕창 고령자 단백질 에너지 보충"),
]

NUT_QUERY = {
    "energy": "노인 에너지 섭취 부족 저체중 소량씩 자주 제공",
    "protein": "노인 단백질 권장량 근감소증 예방 단백질 식품",
    "fiber": "노인 식이섬유 섭취 늘리는 방법",
    "ca": "노인 칼슘 섭취 부족 유제품 대체",
    "vd": "노인 비타민D 부족 햇빛 식품",
    "fe": "노인 철분 섭취 부족",
    "k": "노인 칼륨 섭취",
    "na": "삼삼한 조리 전략 국물 줄이기 천연조미료 향신채 염도 저감",
}

TEXTURE_QUERY = "먹기 쉬운 조리 전략 부드럽게 연육 다진 식재료 촉촉하게 다진식 갈은식"

# 선택된 후보 조치 → 검색 질의.
# 질의는 '이 어르신에게 무엇을 하기로 했는가'에서 나와야 한다.
# 진단·영양소만으로 질의를 만들면 저영양·식사도움 같은 핵심 조치가 검색에서 빠진다.
RULE_QUERY = [
    (("R_MALNUT", "R_LOW_BMI", "R_WEIGHT", "R_UNDER"),
     "노인 저체중 영양불량 영양 강화 조리 에너지 단백질 보충 간식 추가"),
    (("R_DEPEND", "R_ASSIST"),
     "노인 식사 돕기 식사 보조 식사 환경 함께 먹기"),
    (("R_CHEW", "R_SWALLOW", "R_TEXTURE"),
     "씹기 삼킴 어려움 식사 형태 조정 영양 강화 안전한 삼킴"),
    (("R_DEMENTIA", "R_DX_DEMENTIA"),
     "치매 어르신 식사 거부 식사 환경 조성 개인 선호 식기"),
    (("R_LEFT_",),
     "남기는 반찬 대체 제공 음식 선택권 다양한 반찬"),
    (("R_ORAL", "R_DENT"),
     "노인 구강 관리 의치 치아 식사"),
    (("R_ACT", "R_IPAQ", "R_SARCO", "R_LOW_ACT"),
     "노인 신체 활동 저항운동 복합운동 근육량 유지 단백질 함께 제공"),
    (("R_LOW_BMI", "R_MALNUT", "R_SARCO"),
     "근감소증 예방 단백질 체중 1kg당 1.2g 세 끼 나누어 섭취"),
    (("R_DEPRESS", "R_GDS", "R_MOOD"),
     "노인 우울 식욕 저하 식사 환경 함께 식사"),
    (("R_MED", "R_POLY"),
     "노인 약물 부작용 식욕 저하 약물 검토"),
]


def build_queries(features: dict, candidates: list, ctx_rules: dict) -> list[str]:
    """후보 조치·진단·부족 영양소에서 검색 질의를 만든다 (개인 식별정보 제외).

    순서가 중요하다. 질의 수가 제한돼 있으므로, 이 어르신에게 실제로 하기로 한
    조치(후보 규칙)에서 먼저 뽑고 진단·영양소는 그 뒤를 채운다.
    """
    qs: list[str] = []

    def add(q):
        if q and q not in qs:
            qs.append(q)

    # 1) 후보 조치에서 — 가장 먼저
    ids = [c["id"] for c in candidates]
    for prefixes, q in RULE_QUERY:
        if any(i.startswith(p) for i in ids for p in prefixes):
            add(q)

    # 2) 진단 질환 — 질환별 식사 조정 지침
    names = " ".join(str(x) for x in (features.get("diseases") or []))
    for keys, q in DX_QUERY:
        if any(k in names for k in keys):
            add(q)

    # 3) 기준 미달·초과 영양소
    pct = ctx_rules.get("nutrition_pct") or {}
    low = sorted(((v, k) for k, v in pct.items() if k != "na" and isinstance(v, (int, float)) and v < 80))
    for _, k in low[:2]:
        add(NUT_QUERY.get(k))
    if isinstance(pct.get("na"), (int, float)) and pct["na"] > 120:
        add(NUT_QUERY["na"])

    # 4) 식사 형태·삼킴
    if (features.get("texture_level") or 0) >= 1 or features.get("swallowing_difficulty") == 1:
        add(TEXTURE_QUERY)

    # 5) 그래도 비면 규칙 문장 그대로
    if not qs:
        for c in candidates[:2]:
            add(f"{c.get('category', '')} {c.get('staff', '')}".strip())

    return qs[:MAX_QUERIES]


# ─────────────────────────── 검색 ───────────────────────────

# 기관 운영 차원의 권고 — 어르신 개별 조치의 근거가 될 수 없으므로 검색에서 뺀다.
# (인력 배치, 표준 절차, 돌봄 체계, 종사자·보호자 교육, 다직종 팀 구성 …)
EXCLUDE_SECTION = re.compile(r"인력|표준 절차|돌봄 체계|종사자|보호자 교육|다직종|상담의 방식")


def _disabled_sources() -> set:
    """sources.json 에서 enabled=false 인 문헌 id (적재돼 있어도 검색에서 뺀다)"""
    import json
    from pathlib import Path
    try:
        p = Path(__file__).resolve().parent / "knowledge" / "sources.json"
        return {s["id"] for s in json.load(open(p, encoding="utf-8"))["sources"] if s.get("enabled") is False}
    except Exception:
        return set()


def _institutional(row: dict) -> bool:
    return bool(EXCLUDE_SECTION.search(row.get("section") or ""))


def _sources_by_id(sb, ids) -> dict:
    if not ids:
        return {}
    res = sb.table("care_sources").select("id,title,short,org,year,citation,url").in_("id", list(ids)).execute()
    return {r["id"]: r for r in (res.data or [])}


def search(queries: list[str]) -> list[dict]:
    """질의 목록 → 관련 문단 목록 (유사도 순, 문헌·문단 중복 제거)."""
    from dependencies import get_supabase
    sb = get_supabase()
    vecs = embed(queries)
    hits: dict[int, dict] = {}
    for q, v in zip(queries, vecs):
        # 상대 하한을 적용하려면 1등을 알아야 하므로 넉넉히 받아 온 뒤 자른다
        res = sb.rpc("match_care_chunks",
                     {"query_embedding": v, "match_count": PER_QUERY + 8, "min_similarity": MIN_SIM}).execute()
        rows = res.data or []
        if not rows:
            continue
        rows = [r for r in rows if not _institutional(r) and r.get("source_id") not in SEARCH_EXCLUDE
                and r.get("source_id") not in _disabled_sources()]   # [2026-12-01] enabled=false 문헌 제외
        if not rows:
            continue
        floor = rows[0]["similarity"] * REL_CUT
        for row in [r for r in rows if r["similarity"] >= floor][:PER_QUERY]:
            cur = hits.get(row["id"])
            if not cur or row["similarity"] > cur["similarity"]:
                hits[row["id"]] = {**row, "query": q}
    ranked = sorted(hits.values(), key=lambda r: -r["similarity"])[:MAX_SNIPPETS]
    meta = _sources_by_id(sb, {r["source_id"] for r in ranked})
    for r in ranked:
        r["source"] = meta.get(r["source_id"], {})
    return ranked


def _locator(row: dict) -> str:
    bits = [row.get("section") or "", f"p.{row['page']}" if row.get("page") else ""]
    return " · ".join(b for b in bits if b)


def guideline_context(features: dict, candidates: list, ctx_rules: dict):
    """LLM 프롬프트에 넣을 참고 지침 발췌와, 리포트에 쓸 출처 목록을 만든다.

    반환: (snippets_for_prompt, refs)
      snippets_for_prompt: [{"id": "G1", "출처": "...", "내용": "..."}]
      refs:                [{"tag": "G1", "source_id": ..., "title": ..., "citation": ..., "url": ...}]
    실패하면 ([], []) — 지침이 없어도 솔루션 생성은 그대로 진행된다.
    """
    if not enabled():
        return [], []
    try:
        queries = build_queries(features, candidates, ctx_rules)
        if not queries:
            return [], []
        rows = search(queries)
    except Exception as e:                       # 임베딩·네트워크·미적재 모두 여기로
        log.warning("[care] 지침 검색 생략: %r", e)
        return [], []

    return pack(rows)


def guideline_context_pinned(features: dict, candidates: list, ctx_rules: dict, pairs_by_rule: dict,
                             max_pinned: int = 12, max_total: int = 14):
    """[2026-11-24] 개인 솔루션용 근거: ① 후보 규칙마다 연결해 둔 지침 조항을 먼저 ② 남는 자리는 의미 검색으로.
    반환: (snippets, refs, rule_tags) — rule_tags = {rule_id: [그 규칙의 근거 조항 G 번호]}"""
    if not enabled():
        return [], [], {}
    pairs = []
    for ps in pairs_by_rule.values():
        for p in ps:
            if tuple(p) not in pairs:
                pairs.append(tuple(p))
    rows = []
    try:
        rows = by_sections(pairs[:max_pinned])
    except Exception as e:
        log.warning("[care] 고정 근거 조항 읽기 실패: %r", e)
    try:
        queries = build_queries(features, candidates, ctx_rules)
        seen = {(r["source_id"], r.get("section")) for r in rows}
        for r in (search(queries) if queries else []):
            if len(rows) >= max_total:
                break
            if (r["source_id"], r.get("section")) not in seen:
                rows.append(r)
                seen.add((r["source_id"], r.get("section")))
    except Exception as e:
        log.warning("[care] 지침 검색 생략: %r", e)
    if not rows:
        return [], [], {}
    snippets, refs = pack(rows)
    tag_of = {}
    for i, r in enumerate(rows, 1):
        tag_of.setdefault((r["source_id"], r.get("section")), f"G{i}")
    rule_tags = {rid: [tag_of[tuple(p)] for p in ps if tuple(p) in tag_of] for rid, ps in pairs_by_rule.items()}
    return snippets, refs, rule_tags


def pack(rows: list, start: int = 1):
    """검색 결과 → (프롬프트용 발췌, 출처 목록). 개인/시설 양쪽에서 함께 쓴다."""
    snippets, refs = [], []
    for i, row in enumerate(rows, start):
        tag = f"G{i}"
        src = row.get("source") or {}
        label = src.get("citation") or " ".join(str(x) for x in [src.get("title"), src.get("org"), src.get("year")] if x)
        loc = _locator(row)
        text = re.sub(r"\s+", " ", re.sub(r"\*\*|__", "", row["text"])).strip()[:PINNED_CHARS if row.get("pinned") else SNIPPET_CHARS]
        snippets.append({"id": tag, "출처": f"{label}{(' — ' + loc) if loc else ''}", "내용": text})
        refs.append({"tag": tag, "source_id": row["source_id"], "section": row.get("section"),
                     "title": src.get("title") or row["source_id"],
                     "short": src.get("short") or src.get("title") or row["source_id"],
                     "org": src.get("org"), "year": src.get("year"), "citation": label,
                     "locator": loc, "url": src.get("url"), "similarity": round(float(row["similarity"]), 3)})
    return snippets, refs


def by_sections(pairs, per_section: int = 1) -> list[dict]:
    """(문헌 id, 소제목) 목록 → 그 소제목의 문단. 규칙마다 미리 연결해 둔 '고정 근거'용 (임베딩 없이 바로 읽음)."""
    if not pairs:
        return []
    from dependencies import get_supabase
    sb = get_supabase()
    rows = []
    for sid, sec in pairs:
        res = (sb.table("care_chunks").select("id,source_id,section,page,ord,text")
               .eq("source_id", sid).eq("section", sec).order("ord").limit(per_section).execute())
        for r in res.data or []:
            rows.append({**r, "similarity": 1.0, "pinned": True})
    meta = _sources_by_id(sb, {r["source_id"] for r in rows})
    for r in rows:
        r["source"] = meta.get(r["source_id"], {})
    return rows


def context_for_rule(pairs, queries: list[str] | None = None, must: str | None = None, limit: int = 3):
    """시설 규칙의 근거: ① 규칙에 연결해 둔 지침 조항을 먼저 붙이고 ② 자리가 남으면 의미 검색으로 채운다.
    의미 검색 결과는 must(정규식) 키워드가 문단·소제목에 있어야만 쓴다 — 주제와 동떨어진 문단이 붙는 것을 막는다."""
    if not enabled():
        return [], []
    rows = []
    try:
        rows = by_sections(pairs or [])
    except Exception as e:
        log.warning("[care] 고정 근거 조회 실패: %r", e)
    seen = {r["id"] for r in rows}
    if len(rows) < limit and queries:
        try:
            extra = search([q for q in queries if q][:MAX_QUERIES])
        except Exception as e:
            log.warning("[care] 시설 지침 검색 생략: %r", e)
            extra = []
        pat = re.compile(must) if must else None
        for r in extra:
            if r["id"] in seen or (pat and not pat.search(f"{r.get('section') or ''} {r['text']}")):
                continue
            rows.append(r)
            seen.add(r["id"])
            if len(rows) >= limit:
                break
    return pack(rows[:limit])


def context_for(queries: list[str]):
    """질의 문자열을 직접 받아 지침 근거를 찾는다 (시설 규칙의 query 필드용)."""
    if not enabled() or not queries:
        return [], []
    try:
        rows = search([q for q in queries if q][:MAX_QUERIES])
    except Exception as e:
        log.warning("[care] 시설 지침 검색 생략: %r", e)
        return [], []
    return pack(rows)


def status() -> dict:
    """적재 현황 — 설정 화면에서 확인용."""
    out = {"enabled": enabled(), "embed_model": os.getenv("EMBED_MODEL", EMBED_MODEL),
           "openai_key": bool(_openai_key()), "sources": []}
    try:
        from dependencies import get_supabase
        res = get_supabase().table("care_knowledge_status").select("*").execute()
        out["sources"] = res.data or []
    except Exception as e:
        out["error"] = str(e)[:200]
    return out
