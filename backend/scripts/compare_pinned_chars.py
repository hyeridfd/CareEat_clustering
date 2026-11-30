# -*- coding: utf-8 -*-
"""RAG 보완 1단계 1-3 — 연결 근거 길이(DIET_RAG_PINNED_CHARS) 수정 전·후 비교

    python scripts/compare_pinned_chars.py  scripts/reports/agent_modes_420.json  scripts/reports/agent_modes_800.json

  입력: compare_agent_modes 결과 JSON 두 개 (A = 수정 전 420자, B = 수정 후 800자)
  보는 것
    · 전체 요약 (인용·인용 없음·경고·우려·추가확인)
    · 경고 종류별 건수 — 특히 '입력에 없는 숫자' (근거가 잘려 생기던 오탐)
    · 판단 근거에서 '연결 근거'를 인용한 비율
    · 420자를 넘던 연결 조항이 근거로 붙은 판단의 근거 문장 A ↔ B 나란히
  결과: 화면 출력 + 같은 폴더에 compare_pinned_chars_<날짜>.md
"""
from __future__ import annotations

import json
import re
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path

LONG = 420   # 수정 전 잘리던 길이


def load(p):
    return json.load(open(p, encoding="utf-8"))


def warn_kind(w: str) -> str:
    if "입력에 없는 숫자" in w:
        return "입력에 없는 숫자"
    if "인용 없음" in w:
        return "근거 인용 없음"
    if "범위" in w:
        return "범위 밖 값"
    return re.split(r"[:(—]", w)[0].strip()[:20] or "기타"


def walk(res):
    """→ {(어르신, 영역, 문제code): {...}}, 영역별 경고·우려·추가확인"""
    issues, agents = {}, {}
    for sname, s in (res.get("llm") or {}).items():
        for a in s.get("agents") or []:
            ev = {e["tag"]: e for e in a.get("evidence") or []}
            l = a.get("llm") or {}
            agents[(sname, a["agent"])] = {"warnings": l.get("warnings") or [], "concerns": l.get("concerns") or [],
                                           "missing": l.get("missing") or [], "evidence": ev,
                                           "backend": l.get("rag_backend")}
            for i in a.get("issues") or []:
                cites = i.get("cites") or []
                issues[(sname, a["agent"], i["code"])] = {
                    "rationale": i.get("rationale") or "", "cites": cites,
                    "linked_cited": [c for c in cites if (ev.get(c) or {}).get("kind") == "linked"],
                    "sections": [f"{ev[c]['source_id']} · {ev[c]['section']}" for c in cites if c in ev],
                    "all_linked": [f"{e['source_id']} · {e['section']}" for e in ev.values() if e.get("kind") == "linked"],
                }
    return issues, agents


def stats(issues, agents):
    w = Counter(warn_kind(x) for a in agents.values() for x in a["warnings"])
    be = Counter(a["backend"] or "없음" for a in agents.values())
    n = len(issues)
    cited = sum(bool(v["cites"]) for v in issues.values())
    linked = sum(bool(v["linked_cited"]) for v in issues.values())
    return {"판단 수": n, "인용 있음": cited, "인용 없음": n - cited,
            "연결 근거 인용": linked, "연결 근거 인용률": f"{(linked / n if n else 0):.0%}",
            "경고 합계": sum(w.values()), **{f"경고·{k}": v for k, v in w.items()},
            "우려(concerns)": sum(len(a["concerns"]) for a in agents.values()),
            "추가확인(missing)": sum(len(a["missing"]) for a in agents.values()),
            "근거 저장소": ", ".join(f"{k} {v}" for k, v in sorted(be.items()))}


def long_sections(backend: Path) -> set:
    """docs/*.md 에서 본문이 420자를 넘는 조항 (수정 전 잘리던 것)"""
    out = set()
    for f in (backend / "care" / "knowledge" / "docs").glob("*.md"):
        if f.name.startswith("_"):
            continue
        sec, buf = None, []
        for line in re.sub(r"<!--.*?-->", "", f.read_text(encoding="utf-8"), flags=re.S).splitlines() + ["# _end"]:
            h = re.match(r"^#{1,4}\s+(.*)", line)
            if h:
                if sec and len(re.sub(r"\s+", " ", "\n".join(buf)).strip()) > LONG:
                    out.add(f"{f.stem} · {sec}")
                sec, buf = h.group(1).strip(), []
            else:
                buf.append(line)
    return out


def main():
    if len(sys.argv) < 3:
        sys.exit(__doc__)
    pa, pb = Path(sys.argv[1]), Path(sys.argv[2])
    A, B = load(pa), load(pb)
    ia, aa = walk(A)
    ib, ab = walk(B)
    backend = Path(__file__).resolve().parent.parent
    longs = long_sections(backend)

    lines = [f"# 연결 근거 길이 비교 (A={pa.name} · B={pb.name})", f"_{datetime.now():%Y-%m-%d %H:%M}_", "",
             "## 1. 전체", "", "| 지표 | A (420자) | B (800자) | 변화 |", "|---|---|---|---|"]
    sa, sb = stats(ia, aa), stats(ib, ab)
    mixed = [n for n, ag in (("A", aa), ("B", ab)) if len({a["backend"] for a in ag.values() if a["backend"]}) > 1]
    if mixed:
        print(f"[주의] {', '.join(mixed)} 결과에 supabase·local 근거가 섞여 있습니다 — 공정한 비교가 아니므로 다시 돌리세요.\n")
    for k in list(dict.fromkeys(list(sa) + list(sb))):
        va, vb = sa.get(k, 0), sb.get(k, 0)
        d = (vb - va) if isinstance(va, int) and isinstance(vb, int) else ""
        lines.append(f"| {k} | {va} | {vb} | {('+' if isinstance(d, int) and d > 0 else '') + str(d)} |")

    lines += ["", "## 2. 420자를 넘던 연결 조항이 붙은 판단 — 근거 문장 비교", ""]
    hit = 0
    for key in sorted(set(ia) & set(ib)):
        a, b = ia[key], ib[key]
        touched = sorted(set(a["all_linked"] + b["all_linked"]) & longs)
        if not touched:
            continue
        hit += 1
        lines += [f"### {key[0]} · {key[1]} · `{key[2]}`", f"- 걸린 긴 조항: {', '.join(touched)}",
                  f"- **A** (인용 {a['cites']}): {a['rationale']}", f"- **B** (인용 {b['cites']}): {b['rationale']}", ""]
    if not hit:
        lines.append("(해당 판단 없음 — 샘플 어르신에게 긴 조항이 연결되지 않았습니다)")

    lines += ["", "## 3. 영역별 경고 (달라진 곳만)", ""]
    for key in sorted(set(aa) | set(ab)):
        wa, wb = (aa.get(key) or {}).get("warnings", []), (ab.get(key) or {}).get("warnings", [])
        if wa != wb:
            lines += [f"- {key[0]} · {key[1]}", f"  - A: {wa or '없음'}", f"  - B: {wb or '없음'}"]

    lines += ["", "※ LLM 출력은 매번 조금씩 다르므로, 차이가 작으면 각 설정을 2~3회 돌려 평균을 보세요."]
    text = "\n".join(lines)
    print(text)
    out = pb.parent / f"compare_pinned_chars_{datetime.now():%Y%m%d_%H%M}.md"
    out.write_text(text, encoding="utf-8")
    print(f"\n저장: {out}")


if __name__ == "__main__":
    main()
