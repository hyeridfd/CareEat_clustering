# -*- coding: utf-8 -*-
"""벡터 인덱스(ivfflat)가 근거를 놓치는지 점검 — RAG 보완 1단계 1-1

    python scripts/check_vector_index.py            # 기본 k=5
    python scripts/check_vector_index.py --k 8

  비교하는 것
    A) match_care_chunks RPC   — DB 가 인덱스(ivfflat, probes 기본 1)를 타서 돌려주는 결과
    B) 정답(전수 비교)          — care_chunks 의 임베딩을 전부 받아 파이썬에서 코사인 유사도를 직접 계산

  B 에는 있는데 A 에 없는 문단 = 인덱스 때문에 놓친 근거.
  질의는 diet/agents/rag.py 의 영역 기본 질의(AGENT_QUERY)를
    ① 영역 문헌 범위 제한(only_sources) 있이  ② 범위 제한 없이  두 번 돌린다.

  ※ 임베딩 호출: 질의 7개 × 1회 (text-embedding-3-small, 비용 무시할 수준)
  ※ 결과는 scripts/reports/vector_index_check_<날짜>.json 에도 저장된다.
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from datetime import datetime
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND))

from dotenv import load_dotenv                                  # noqa: E402
load_dotenv(BACKEND / ".env")

from dependencies import get_supabase                           # noqa: E402
from care.retrieval import embed                                # noqa: E402
from diet.agents.rag import AGENT_QUERY, AGENT_SOURCES, MIN_SIM  # noqa: E402


def _vec(v):
    return json.loads(v) if isinstance(v, str) else list(v)


def load_all(sb) -> list[dict]:
    """care_chunks 전체 (enabled 문헌만) — 1000건씩 나눠 받는다"""
    enabled = {r["id"] for r in sb.table("care_sources").select("id,enabled").execute().data if r.get("enabled")}
    rows, start, step = [], 0, 1000
    while True:
        got = (sb.table("care_chunks").select("id,source_id,section,embedding")
               .not_.is_("embedding", "null").order("id").range(start, start + step - 1).execute().data or [])
        rows += got
        if len(got) < step:
            break
        start += step
    out = []
    for r in rows:
        if r["source_id"] not in enabled:
            continue
        v = _vec(r["embedding"])
        n = math.sqrt(sum(x * x for x in v)) or 1.0
        out.append({"id": r["id"], "source_id": r["source_id"], "section": r["section"], "v": v, "n": n})
    return out


def exact(chunks, q, k, min_sim, sources=None):
    qn = math.sqrt(sum(x * x for x in q)) or 1.0
    scored = []
    for c in chunks:
        if sources and c["source_id"] not in sources:
            continue
        sim = sum(a * b for a, b in zip(q, c["v"])) / (qn * c["n"])
        if sim > min_sim:
            scored.append((sim, c))
    scored.sort(key=lambda t: -t[0])
    return [{"id": c["id"], "source_id": c["source_id"], "section": c["section"], "similarity": round(s, 4)}
            for s, c in scored[:k]]


def via_rpc(sb, q, k, min_sim, sources=None):
    res = sb.rpc("match_care_chunks", {"query_embedding": q, "match_count": k,
                                       "min_similarity": min_sim, "only_sources": sources}).execute()
    return [{"id": r["id"], "source_id": r["source_id"], "section": r["section"],
             "similarity": round(float(r["similarity"]), 4)} for r in (res.data or [])]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--k", type=int, default=5)
    ap.add_argument("--min-sim", type=float, default=MIN_SIM)
    a = ap.parse_args()

    sb = get_supabase()
    print("\n1) 청크 읽기")
    chunks = load_all(sb)
    by_src = {}
    for c in chunks:
        by_src[c["source_id"]] = by_src.get(c["source_id"], 0) + 1
    print(f"   임베딩 있는 청크 {len(chunks)}개 · 문헌 {len(by_src)}개")
    if not chunks:
        print("   [!!] 적재된 청크가 없습니다 — scripts/ingest_guidelines.py 먼저 실행")
        return

    agents = list(AGENT_QUERY)
    vecs = embed([AGENT_QUERY[ag] for ag in agents])

    print(f"\n2) RPC(인덱스) vs 전수 비교   k={a.k}, 하한={a.min_sim}")
    report, tot_exp, tot_hit = [], 0, 0
    for ag, q in zip(agents, vecs):
        for label, srcs in (("영역 제한", AGENT_SOURCES.get(ag)), ("제한 없음", None)):
            ex = exact(chunks, q, a.k, a.min_sim, srcs)
            rp = via_rpc(sb, q, a.k, a.min_sim, srcs)
            ex_ids, rp_ids = {r["id"] for r in ex}, {r["id"] for r in rp}
            missed = [r for r in ex if r["id"] not in rp_ids]
            tot_exp += len(ex_ids)
            tot_hit += len(ex_ids & rp_ids)
            mark = "  [OK]" if not missed else "  [!!]"
            print(f"{mark} {ag:<12} {label}: 정답 {len(ex)}개 · RPC {len(rp)}개 · 놓침 {len(missed)}개")
            for m in missed:
                print(f"         놓친 문단  {m['similarity']:.3f}  {m['source_id']} — {m['section']}")
            report.append({"agent": ag, "query": AGENT_QUERY[ag], "scope": label, "exact": ex, "rpc": rp,
                           "missed": missed})

    recall = tot_hit / tot_exp if tot_exp else 1.0
    print(f"\n3) 결과: RPC 재현율(recall) {recall:.1%}  ({tot_hit}/{tot_exp})")
    if recall < 0.999:
        print("   → 인덱스가 근거를 놓치고 있습니다. sql/care_schema_v10.sql 로 인덱스를 지운 뒤 다시 실행해 보세요.")
    else:
        print("   → 놓치는 근거 없음. (인덱스를 지우지 않아도 되지만, 청크 수가 적어 지워도 손해는 없습니다)")

    out = BACKEND / "scripts" / "reports" / f"vector_index_check_{datetime.now():%Y%m%d_%H%M}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    json.dump({"k": a.k, "min_sim": a.min_sim, "chunks": len(chunks), "by_source": by_src,
               "recall": round(recall, 4), "detail": report}, open(out, "w", encoding="utf-8"),
              ensure_ascii=False, indent=1)
    print(f"   저장: {out.relative_to(BACKEND)}")


if __name__ == "__main__":
    main()
