# -*- coding: utf-8 -*-
"""
pipeline.py  ─  맞춤 식단 설계 파이프라인 (서버판, Neo4j·LangGraph 없이)
=====================================================================
에이전트(agent_substitute_1018)와 같은 순서·같은 규칙으로 동작한다.

  ① 어르신 프로파일   care_assessments.features(질환·키·체중·나이·식사형태) + 식단 설정(매운 음식)
  ② 후보 메뉴         data/pool.json(build_pool.py: 레시피 DB × 식약처 영양성분 DB, 식품코드 매핑)
                      ※ 레시피·영양 DB·build_pool.py 가 pool.json 보다 새로우면 읽을 때 자동으로 다시 만든다
                      ※ 기존 에이전트 스냅샷(605개)은 data/pool_v0.json 으로 보관
                      → 나트륨 보정·표준 배식 비율
                      → 시설 선호 점수 → 주의 재료 감점 → 한 그릇·다진찬 속성
  ③ 일반식 최적화     MOEA/D(moead.py, 벤치마크로 튜닝 — 이전: NSGA-II nsga2.py) 28일 × 18칸, f1 영양 · f2 비용(예산+재고) · f3 다양성(반복·편중) · f4 조화(한 끼 내부 조합·선호·규칙)
                      → 균형 해 선택(moo_metrics.select_balanced)
  ④ 개인화           식사형태(죽·백김치, meal_form.py) + 질환 맞춤 대체찬(substitute_agent.py)
  ⑤ 배식량           균형 배식 + 현장 단계(serving_agent.py)
  ⑥ 집계             대체찬 지침 · 발주 · 죽 계획 · 배식 기준 충족

시설 선호도(facility_preference.py)는 별도 함수 refresh_preference()로 잔반 기록에서 갱신한다.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import threading
import uuid
from collections import defaultdict

import numpy as np
import pandas as pd

from . import registry
from . import nsga2
from .base_standard import BaseStandard
from .ingredient_policy import apply_caution_penalty
from .meal_rules import apply_meal_rules, effective_meal
from .moo_metrics import evaluate_front, select_balanced
from .patient_profile_final import PatientProfile, Sex, KidneyType
from .problem import MealPlanProblem, DAILY_SLOTS, N_DAYS, N_SLOTS
from .sodium_config import apply_sodium_adjustment

DATA_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")
POOL_JSON = os.path.join(DATA_DIR, "pool.json")
LOCK = threading.Lock()          # 한 번에 한 설계만 (메모리·전역 상태 보호)
_POOL_LOCK = threading.Lock()


def ensure_pool() -> str:
    """pool.json 이 레시피·영양 DB보다 오래됐으면 build_pool 로 다시 만든다. 반환: POOL_JSON 경로"""
    from . import build_pool as BP
    with _POOL_LOCK:
        try:
            paths = BP.default_paths()
            if BP.is_stale(POOL_JSON, paths):
                BP.rebuild(out=POOL_JSON, paths=paths, verbose=False)
        except Exception as e:                       # 재생성 실패(파일 없음·쓰기 불가 등) → 기존 pool.json 사용
            if not os.path.exists(POOL_JSON):
                raise
            print(f"  [후보 풀] ⚠ pool.json 재생성 실패 → 기존 파일 사용: {e}")
    return POOL_JSON

# [2026-11-26] 일반식 최적화 알고리즘 — "moead"(기본, 튜닝된 MOEA/D) | "nsga2"(이전 방식)
#   scripts/moea_benchmark_v2.ipynb: 4종 비교·격자 탐색·검증 결과 MOEA/D(기준 방향 91/120 · T 30 · 변이 1) 채택
#   실행 강도는 아래 PRESETS 의 평가 횟수(개체 수 × (세대 수 + 1))를 그대로 쓴다 — standard = 22,650회
OPTIMIZER = "moead"

PRESETS = {                       # 실행 강도 (개체 수, 세대 수) — MOEA/D 는 같은 평가 횟수로 환산
    "quick":    (100, 80),
    "standard": (150, 150),
    "thorough": (200, 250),
}
MEAL_NAMES = ["아침", "점심", "저녁"]
SLOT_CATS = [("밥", "밥"), ("국", "국"), ("주찬", "주찬"), ("부찬1", "부찬"), ("부찬2", "부찬"), ("김치", "김치")]
SURVEY_SLOT = {"밥/죽": "밥", "국/탕": "국", "주찬": "주찬", "부찬1": "부찬", "부찬2": "부찬", "김치1": "김치", "김치2": "김치"}
BUDGET_PER_MEAL = 10000            # 기본 끼니당 식단가 — 시설이 실행할 때 입력하면 그 값을 쓴다 (budget_per_meal)


def budget_of(value) -> int:
    """시설 입력 끼니당 식단가 → 정수(원). 비었으면 기본값"""
    try:
        v = int(float(value))
        return v if v > 0 else BUDGET_PER_MEAL
    except (TypeError, ValueError):
        return BUDGET_PER_MEAL


# ══════════════════════════════════════════════════════════════
# ① 어르신 프로파일
# ══════════════════════════════════════════════════════════════
def _num(v, default=None):
    try:
        f = float(v)
        return default if np.isnan(f) else f
    except (TypeError, ValueError):
        return default


def parse_meal_form(resident_form: str | None, survey_type: str | None) -> tuple[str, str]:
    """('밥'|'죽', '일반찬'|'다진찬'|'갈찬')
    resident_form 예: '일반밥/다진찬', '죽/일반찬', '갈죽/갈찬'  ·  survey_type 예: '일반식', '다진식', '갈은식(믹서식)'"""
    f = str(resident_form or "")
    if "/" in f:
        rice, side = f.split("/", 1)
        rice = "죽" if ("죽" in rice) else "밥"
        side = "갈찬" if "갈" in side else "다진찬" if "다진" in side else "일반찬"
        return rice, side
    t = str(survey_type or "")
    if "갈" in t or "유동" in t:
        return "죽", "갈찬"
    if "다진" in t:
        return "밥", "다진찬"
    return "밥", "일반찬"


USE_KIDNEY = False


def build_profiles(residents: list, assessments: dict, settings: dict, ehr: dict | None = None) -> tuple[list, dict, list]:
    """→ (PatientProfile 목록, {elderly_id: 표시 정보}, 제외 목록)
    PatientProfile.name 에는 elderly_id 를 넣는다 (이름 중복 방지)."""
    profiles, meta, skipped = [], {}, []
    for r in residents:
        eid = r["id"]
        name = r.get("name") or r.get("elderly_name") or eid
        a = assessments.get(eid)
        f = (a or {}).get("features") or {}
        if not a:
            skipped.append({"elderly_id": eid, "display_name": name, "reason": "평가 기록 없음"})
            continue
        dx = [str(x) for x in (f.get("diseases") or [])]
        diseases = []
        if any("당뇨" in d for d in dx) or _num(f.get("dx_diabetes"), 0) == 1:
            diseases.append("당뇨병")
        from .agents.domain import bp_hypertension
        htn_by_bp = False
        if any("고혈압" in d for d in dx) or _num(f.get("dx_hypertension"), 0) == 1:
            diseases.append("고혈압")
        elif bp_hypertension(f.get("sbp"), f.get("dbp")):
            # [2026-11-09] 진단 기록이 없어도 수축기 ≥140 또는 이완기 ≥90 mmHg 이면 고혈압으로 판단
            diseases.append("고혈압")
            htn_by_bp = True
        # 1차 버전: 신장질환은 없는 것으로 가정 (당뇨·고혈압·치매만 반영). 켜려면 USE_KIDNEY=True
        kidney = USE_KIDNEY and any("신장" in d for d in dx)
        if kidney:
            diseases.append("신장질환")
        dementia = any("치매" in d for d in dx) or _num(f.get("dx_dementia"), 0) == 1
        h, w = _num(f.get("height_cm")), _num(f.get("weight_kg"))
        bmi = round(w / (h / 100) ** 2, 1) if h and w and h > 100 else 22.0
        female = _num(f.get("female"), 1) == 1
        age = int(_num(f.get("age"), 80) or 80)
        rice, side = parse_meal_form(r.get("meal_form"), f.get("meal_form"))
        st = settings.get(eid) or {}
        p = PatientProfile(
            name=eid, sex=Sex.FEMALE if female else Sex.MALE, age=age, bmi=bmi,
            waist_cm=82.0 if female else 87.0, diseases=diseases, budget_per_meal=BUDGET_PER_MEAL,
            kidney_type=KidneyType.NON_DIALYSIS if kidney else None,
            meal_texture_rice=rice, meal_texture_side=side,
            dementia=dementia, no_spicy=bool(st.get("no_spicy")),
        )
        # [다중 에이전트] 영역별 에이전트가 쓸 어르신 전체 정보 (에이전트마다 필요한 부분만 잘라서 전달)
        from .agents import build_context
        e_ = (ehr or {}).get(eid) or {}
        p.context = build_context(r, f, rice, side, e_.get("medications"), e_.get("allergies"))
        try:                                             # [12/4] 프로그램 유형(과천 A/B/C · 블루푸드 C1~C3) → 영양 기준 V2 의 유형별 기준
            from . import program as _pg
            p.context["_program_group"] = _pg.resident_type(p)["group"]
        except Exception:
            pass
        profiles.append(p)
        meta[eid] = {"display_name": name, "type": p.disease_type_label + ("·치매" if dementia else ""),
                     "texture": f"{rice}/{side}", "diseases": diseases, "dementia": dementia, "htn_by_bp": htn_by_bp,
                     "no_spicy": p.no_spicy, "bmi": bmi, "age": age, "sex": "여" if female else "남",
                     "target_energy": p.target_energy, "sodium_max": p.constraint.sodium_max}
    return profiles, meta, skipped


USE_AGENT_CONSTRAINTS = True     # True: 에이전트 종합 기준을 개인 기준으로 사용 (숫자는 기존과 같음 · 출처 기록)


def apply_agents(profiles: list, progress=None, refiner: str = "off", prev: dict | None = None,
                 agent_mode: str = "rule") -> dict:
    """[Stage 1] 관리자 에이전트 → 영역별 에이전트 7종 병렬 독립 평가 → 종합
    [Stage 2] refiner="llm" 이면 LLM 임상 영양사가 어르신별로 충돌 조정·기준 조정·우선순위 재평가 (agents/refine.py)
              prev = 이전 설계의 {elderly_id: refine 결과} — 입력이 같으면 다시 호출하지 않고 재사용 (영양사 수정본)
    [Stage 3] 우선순위 S(j) → p.priority_weights → 대체찬 배분 가중치 (substitute_agent.priority_weights)
    · 개인 영양 기준(p.constraint) = 종합 기준 (같은 영양소는 더 엄격한 값, 출처 에이전트 기록)
    · p.avoid = 약물·알레르기로 피할 식재료 (대체찬·제품 선택의 절대 조건)
    → {elderly_id: {agents, synth}} (결과 저장용)"""
    from .agents import assess_residents, to_json
    from .patient_profile_final import NutritionConstraint
    ctxs = {p.name: getattr(p, "context", {}) or {} for p in profiles}
    judge = None
    if agent_mode == "llm":
        # [Stage 1 + RAG] 영역마다 근거 문단을 검색하고 LLM 영역 전문가가 판단을 정제 (agents/llm_agent.py)
        from .agents.llm_agent import make_judge
        judge = make_judge()
    import os
    from .agents import graph as G
    if G.available() and os.getenv("DIET_LANGGRAPH", "1") != "0":
        # [2026-11-11] LangGraph 워크플로우: START → 7개 영역 노드(병렬) → 1단계 종합 → (2단계 정제) → 3단계 종합·안전성 → END
        #   어르신마다 그래프 1회, 여러 명은 batch 로 동시에 (agents/graph.py)
        if progress: progress("LangGraph 에이전트 워크플로우" + (" · AI 영역 전문가(근거 검색)" if judge else "")
                              + (" · AI 임상 영양사" if refiner == "llm" else ""))
        gr = G.run(ctxs, judge=judge, refiner=refiner, prev=prev)
        res = {eid: {"agents": v["agents"], "synth": v["synth"]} for eid, v in gr.items()}
        refs = {eid: v["refine"] for eid, v in gr.items() if refiner == "llm" and v["refine"]}
        return _finish_agents(profiles, res, refs)
    if progress: progress("영역별 에이전트 평가" + (" · AI 영역 전문가(근거 검색)" if judge else ""))
    res = assess_residents(ctxs, judge=judge)
    stage1 = {eid: json.loads(json.dumps(v["synth"], default=str)) for eid, v in res.items()}   # 3단계 잠금·범위 기준점
    refs = {}
    if refiner == "llm":
        from .agents.refine import apply_refine, refine_all
        refs = refine_all(ctxs, res, prev=prev, progress=progress)
        for eid in res:
            res[eid]["synth"] = apply_refine(res[eid]["synth"], refs.get(eid) or {})
            if refs.get(eid, {}).get("mode") == "llm":
                refs[eid] = {**refs[eid], "energy_rescaled": res[eid]["synth"].get("energy_rescaled") or []}
    # [3단계] 종합·안전성 검증: 안전성 → 우선순위(파레토) → 지침 충돌 조정 → 약물·질환 강제 제약 (agents/synthesis.py)
    #   충돌 전문가(LLM)는 AI 임상 영양사(refiner="llm")를 켰을 때만, 충돌이 확인된 어르신·충돌에만 호출
    from .agents.synthesis import finalize
    use_sp = refiner == "llm"
    if use_sp and progress:
        progress("종합·안전성 검증 (충돌별 질환 전문가)")
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=8) as ex:
        futs = {eid: ex.submit(finalize, res[eid]["synth"], ctxs[eid], stage1[eid], res[eid]["agents"], None, use_sp)
                for eid in res}
        for eid, f in futs.items():
            res[eid]["synth"] = f.result()
    return _finish_agents(profiles, res, refs)


def _finish_agents(profiles: list, res: dict, refs: dict) -> dict:
    """종합 결과 → 어르신 프로필(개인 기준·목표 열량·피할 식재료·우선순위 가중치) + 저장용 JSON"""
    from .agents import to_json
    from .patient_profile_final import NutritionConstraint
    from .substitute_agent import priority_weights
    mismatch = []
    for p in profiles:
        syn = res[p.name]["synth"]
        new = NutritionConstraint(**{k: v["value"] for k, v in syn["constraints"].items()})
        old = p.constraint
        for k in vars(old):
            a_, b_ = getattr(old, k), getattr(new, k)
            if k in ("energy_min", "energy_max") and a_ is None:
                continue                                   # 기존: 질환 없으면 미지정(=500~800 기본)
            if (a_ or 0) != (b_ or 0) and abs((a_ or 0) - (b_ or 0)) > 0.01:
                mismatch.append((p.name, k, a_, b_))
        if USE_AGENT_CONSTRAINTS:
            p.constraint = new
            p.target_energy = syn["target_energy"]
            p.energy_basis = syn.get("energy_basis")
        p.avoid = [a for a in syn["avoid"] if a.get("hard")]
        p.priorities = syn["priorities"]
        p.priority_weights = priority_weights(syn["priorities"])
    if mismatch:
        print(f"  [에이전트] 기존 기준과 다른 값 {len(mismatch)}건 (예: {mismatch[:3]})")
    out = to_json(res)
    for eid, v in out.items():
        p = next(x for x in profiles if x.name == eid)
        v["priority_weights"] = p.priority_weights
        if eid in refs:
            v["refine"] = refs[eid]
    return out


def _sync_meta(profiles, meta):
    """Stage 2 로 바뀐 목표 열량·나트륨 상한을 화면용 meta 에도 반영"""
    for p in profiles:
        if p.name in meta:
            meta[p.name]["target_energy"] = p.target_energy
            meta[p.name]["sodium_max"] = p.constraint.sodium_max
            meta[p.name]["energy_basis"] = getattr(p, "energy_basis", None)      # [12/3] 열량 계산 근거 (화면 표시)


# ══════════════════════════════════════════════════════════════
# ② 후보 메뉴
# ══════════════════════════════════════════════════════════════
# ── [2026-11-28] 공급사 가격 (발주 시스템 식재료 ↔ 우리 식재료 매핑 결과) ─────────────────
#   매핑 파이프라인(backend/mapping)이 매일 Supabase ingredient_price_daily 에 쓰는 식재료별 g당 가격
#   (두 공급사 중 오늘 최저가, mapping.config.OPTIMIZE_COL) 으로 메뉴 재료비를 다시 계산한다.
#     메뉴 재료비(1인분, 배식 비율 적용 전) = Σ 원재료 실사용량(g) × g당 가격
#     · 실사용량은 손질 전 쓰는 양(예: 고등어 60 g, 먹는 부분 35 g)이라 폐기율로 다시 나누지 않는다
#     · 가격이 없는 재료는 0원(값을 채워 넣지 않음) → cost_missing 에 남겨 '가격 없는 식재료'로 보여 준다
#   가격을 못 읽으면(로컬 실행·Supabase 장애) pool.json 의 예전 비용(소매 시세)을 그대로 쓰고 출처를 표시한다.
#   DIET_PRICE_SOURCE=legacy 면 항상 예전 비용.
PRICE_TTL = 600
_PRICE_CACHE: dict = {"at": 0.0, "prices": None, "date": None, "error": None}
PRICE_INFO: dict = {"source": "legacy", "date": None, "n_prices": 0, "error": None}

# [2026-11-28] 가격 없는 재료가 든 메뉴는 후보에서 뺀다 (DIET_EXCLUDE_UNPRICED=0 이면 끔)
#   · '상품 아님' 재료(육수·국물·쌀뜨물·소금물·반죽 등 조리 중간물)는 가격이 없어도 된다 — 매핑과 같은 규칙
#   · 쌀밥·배추김치(화이트리스트)는 식단 구조상 항상 남긴다
#   · 한 칸의 후보가 MIN_KEEP 보다 적어지면 최적화가 돌지 않으므로, 가격 없는 재료 비중이 가장 작은 메뉴로 채우고 표시한다
EXCLUDE_UNPRICED = os.getenv("DIET_EXCLUDE_UNPRICED", "1") != "0"
MIN_KEEP = {"밥": 5, "국": 40, "주찬": 40, "부찬": 60, "김치": 3}
_NOT_PRODUCT_RE = re.compile(r"(육수|국물|뜨물|소금물|설탕물|전분물|다시물|반죽)$|^(끓는|찬|따뜻한|얼음|생수)?물(\(|$)|^얼음$|^(쌀)?밥$")
_NOT_PRODUCT_EXCEPT = ("스톡", "시판", "농축", "분말", "액상", "티백", "큐브", "통조림", "레토르트", "소스")


def _not_product(name: str, iid: str) -> bool:
    """식품코드가 없는 조리 중간물(육수·국물 등) — 상품으로 사지 않으므로 가격이 없어도 된다"""
    if not str(iid).startswith("Recipe_NAME:"):
        return False
    try:
        from mapping.normalize import is_not_product        # 매핑 파이프라인과 같은 규칙 (있으면)
        return bool(is_not_product(name, None))
    except Exception:
        n = re.sub(r"\(.*?\)", "", str(name)).strip() or str(name)
        return not any(e in name for e in _NOT_PRODUCT_EXCEPT) and bool(_NOT_PRODUCT_RE.search(n))


def supplier_prices(force: bool = False) -> tuple[dict | None, str | None, str | None]:
    """{식재료ID: g당 가격}, 가격 기준일, 오류 — 10분 동안 기억"""
    import time as _t
    if not force and _PRICE_CACHE["prices"] is not None and _t.time() - _PRICE_CACHE["at"] < PRICE_TTL:
        return _PRICE_CACHE["prices"], _PRICE_CACHE["date"], None
    try:
        try:
            from dependencies import get_supabase
        except ImportError:                      # 실험 스크립트 등 fastapi 없이 돌릴 때 — supabase 만으로 연결
            def get_supabase():
                from supabase import create_client
                url, key = os.getenv("SUPABASE_URL"), os.getenv("SUPABASE_KEY")
                if not url or not key:
                    raise RuntimeError("SUPABASE_URL / SUPABASE_KEY 환경변수가 없습니다 (backend/.env 확인)")
                return create_client(url, key)
        try:
            from mapping.config import OPTIMIZE_COL as col
        except Exception:
            col = "price_per_g"
        sb = get_supabase()
        out, dates, start = {}, [], 0
        while True:
            rows = (sb.table("ingredient_price_latest").select(f"ingredient_id,{col},price_date")
                    .range(start, start + 999).execute().data or [])
            for r in rows:
                if r.get(col) is not None:
                    out[r["ingredient_id"]] = float(r[col])
                    dates.append(str(r.get("price_date") or ""))
            if len(rows) < 1000:
                break
            start += 1000
        if not out:
            raise RuntimeError("ingredient_price_latest 가 비어 있습니다")
        day = max(dates) if dates else None
        _PRICE_CACHE.update({"at": _t.time(), "prices": out, "date": day, "error": None})
        return out, day, None
    except Exception as e:                       # 가격을 못 읽어도 식단 설계는 계속 (예전 비용)
        return None, None, str(e)[:200]


# [2026-11-30] 공급사 가격이 없는 재료를 0원으로 두지 않고 추정 가격으로 채운다 (DIET_IMPUTE_PRICE=0 이면 끔)
#   순서: ① 같은 식품대분류(식약처) 공급사 g당 가격 중앙값 (가격 있는 재료 5개 이상일 때)
#         ② 예전 소매 시세(data/ingredient_prices.json, 이름 기준)
#         ③ 공급사 g당 가격 전체 중앙값
#   '상품 아님'(육수·국물 등 조리 중간물)은 채우지 않는다(0원). 메뉴마다 공급사 가격으로 덮인 중량 비율을 남겨
#   화면에 '가격 커버리지(%)'로 보여 준다.
IMPUTE_PRICE = os.getenv("DIET_IMPUTE_PRICE", "1") != "0"
_ING_CAT: dict | None = None


def _ingredient_categories() -> dict:
    """식재료ID → 식약처 식품대분류 (매핑 대상 목록 mapping/data/공급사매핑_대상_식재료.xlsx)"""
    global _ING_CAT
    if _ING_CAT is None:
        _ING_CAT = {}
        path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "mapping", "data", "공급사매핑_대상_식재료.xlsx")
        try:
            d = pd.read_excel(path, usecols=["식재료ID", "식품대분류"])
            _ING_CAT = dict(zip(d["식재료ID"].astype(str), d["식품대분류"].astype(str)))
        except Exception:
            pass
    return _ING_CAT


def _imputer(prices: dict):
    """(원재료명, 식재료ID) → (추정 g당 가격, 방법)"""
    from .build_pool import default_paths, load_prices, price_per_g
    cats = _ingredient_categories()
    by_cat: dict = {}
    for iid, p in prices.items():
        by_cat.setdefault(cats.get(iid, ""), []).append(p)
    med = {c: float(np.median(v)) for c, v in by_cat.items() if c and len(v) >= 5}
    overall = float(np.median(list(prices.values()))) if prices else None
    legacy = load_prices(default_paths()["prices"])

    def f(name: str, iid: str):
        c = cats.get(iid)
        if c in med:
            return med[c], f"{c} 중앙값"
        p = price_per_g(legacy, name)
        if p is not None:
            return p, "예전 소매 시세"
        return overall, "전체 중앙값"
    return f


def apply_supplier_prices(pool: dict, exclude_unpriced: bool | None = None) -> dict:
    """pool.json 메뉴의 cost(·_raw.cost)를 공급사 가격으로 바꾼다 — apply_sodium_adjustment(배식 비율) 전에 부른다."""
    if os.getenv("DIET_PRICE_SOURCE", "supplier") == "legacy":
        PRICE_INFO.update({"source": "legacy", "date": None, "n_prices": 0, "error": "DIET_PRICE_SOURCE=legacy"})
        return pool
    prices, day, err = supplier_prices()
    if prices is None:
        PRICE_INFO.update({"source": "legacy", "date": None, "n_prices": 0, "error": err})
        return pool
    n_menu = n_full = 0
    impute = _imputer(prices) if IMPUTE_PRICE else None
    for ms in pool.values():
        for m in ms:
            ings, ids = m.get("ingredients") or {}, m.get("ingredient_ids") or {}
            if not ings:
                continue
            cost, lack, lack_g, tot_g, est = 0.0, [], 0.0, 0.0, {}
            for name, g in ings.items():
                iid = ids.get(name, "")
                p = prices.get(iid)
                if p is not None:
                    cost += float(g or 0) * p
                    tot_g += float(g or 0)
                elif not _not_product(name, iid):
                    lack.append(name)
                    lack_g += float(g or 0)
                    tot_g += float(g or 0)
                    if impute is not None:                  # 0원으로 두지 않고 추정 가격으로
                        ep, how = impute(name, iid)
                        if ep is not None:
                            cost += float(g or 0) * ep
                            est[name] = how
            m["cost_estimated"] = est
            m["cost_priced_g"], m["cost_total_g"] = round(tot_g - lack_g, 2), round(tot_g, 2)
            m["cost"] = round(cost)
            if isinstance(m.get("_raw"), dict):
                m["_raw"]["cost"] = round(cost)
            m["cost_complete"], m["cost_missing"] = not lack, lack
            m["cost_missing_share"] = round(lack_g / tot_g, 4) if tot_g else 0.0
            n_menu += 1
            n_full += not lack
    excluded = {}
    if exclude_unpriced is None:
        exclude_unpriced = EXCLUDE_UNPRICED
    if exclude_unpriced:
        from .problem import WHITELIST
        for cat, ms in pool.items():
            keep = [m for m in ms if m.get("cost_complete", True) or m["menu_name"] in WHITELIST]
            need = MIN_KEEP.get(cat, 0) - len(keep)
            short = 0
            if need > 0:                          # 후보가 너무 적으면 가격 없는 재료 비중이 작은 메뉴로 채움
                rest = sorted((m for m in ms if m not in keep), key=lambda m: (m.get("cost_missing_share", 1), len(m.get("cost_missing") or [])))
                fill = rest[:need]
                for m in fill:
                    m["cost_incomplete_kept"] = True
                keep += fill
                short = len(fill)
            excluded[cat] = {"before": len(ms), "after": len(keep), "kept_incomplete": short}
            pool[cat] = keep
    PRICE_INFO.update({"source": "supplier", "date": day, "n_prices": len(prices), "error": None,
                       "menus": n_menu, "menus_full": n_full, "exclude_unpriced": bool(exclude_unpriced), "excluded": excluded,
                       "impute": bool(IMPUTE_PRICE)})
    return pool


def load_pool(pool_scores: dict | None = None, exclude_unpriced: bool | None = None) -> dict:
    """exclude_unpriced=False: 이미 만든 식단을 다시 계산할 때 — 그 식단의 메뉴가 후보에서 빠지면
    records_to_chrom 이 다른 메뉴로 바꿔 버리므로 가격 없는 메뉴도 남긴다."""
    pool = json.load(open(ensure_pool(), encoding="utf-8"))
    pool = apply_supplier_prices(pool, exclude_unpriced)    # [2026-11-28] 공급사 가격으로 재료비 (배식 비율 전)
    pool = apply_sodium_adjustment(pool, verbose=False)
    if pool_scores:
        for ms in pool.values():
            for m in ms:
                if m["menu_name"] in pool_scores:
                    m["preference_score"] = pool_scores[m["menu_name"]]
    pool = apply_caution_penalty(pool, verbose=False)
    return apply_meal_rules(pool, verbose=False)


def inventory_from_rows(items: list, start_date) -> dict | None:
    """diet_inventory.items [{식재료명, 재고량(g), 유통기한}] → inventory.InventoryModel 입력"""
    rows = [x for x in (items or []) if str(x.get("식재료명") or "").strip() and _num(x.get("재고량(g)"), 0) > 0]
    if not rows:
        return None
    start = pd.to_datetime(start_date).date() if start_date else dt.date.today()
    df = pd.DataFrame(rows)
    df["식재료명"] = df["식재료명"].astype(str).str.strip()
    df["재고량(g)"] = pd.to_numeric(df["재고량(g)"], errors="coerce").fillna(0)
    exp = pd.to_datetime(df.get("유통기한"), errors="coerce")
    df["남은일수"] = [(e.date() - start).days if pd.notna(e) else N_DAYS + 1 for e in exp]
    df = df.groupby("식재료명", as_index=False).agg({"재고량(g)": "sum", "남은일수": "min"})
    return {"items": df, "start": start}


# ══════════════════════════════════════════════════════════════
# ③ 일반식
# ══════════════════════════════════════════════════════════════
USE_HARMONY = True


def harmony_table(pool):
    """조화 점수표 (data/harmony/harmony_model.json 이 있을 때만)"""
    if not USE_HARMONY:
        return None
    from .harmony import HarmonyTable, enabled
    return HarmonyTable(pool) if enabled() else None


def menu_records(problem: MealPlanProblem, chrom) -> list:
    pool = problem.pool
    rows = []
    hs = problem.meal_harmony(chrom)
    for day in range(N_DAYS):
        base = day * N_SLOTS
        for mi, meal_name in enumerate(MEAL_NAMES):
            raw = [pool[cat][int(chrom[base + mi * 6 + s]) % len(pool[cat])] for s, (_, cat) in enumerate(SLOT_CATS)]
            meal = effective_meal(raw)
            row = {"일차": f"{day + 1}일", "끼니": meal_name}
            for (slot, _), m in zip(SLOT_CATS, meal):
                row[slot] = m["menu_name"]
            row["열량(kcal)"] = round(sum(m.get("energy", 0) or 0 for m in meal), 1)
            row["나트륨(mg)"] = round(sum(m.get("sodium", 0) or 0 for m in meal), 1)
            row["단백질(g)"] = round(sum(m.get("protein", 0) or 0 for m in meal), 1)
            row["비용(원)"] = round(sum(m.get("cost", 0) or 0 for m in meal))
            notes = [f"{m['menu_name']}({m.get('texture')})" for m in meal[1:] if m.get("texture") in ("부적합", "주의")]
            row["다진찬주의"] = " / ".join(notes) if notes else "-"
            if hs is not None:
                row["조화"] = round(float(hs[day * 3 + mi]), 3)
            rows.append(row)
    return rows


def records_to_chrom(problem: MealPlanProblem, records: list) -> np.ndarray:
    idx = {cat: {m["menu_name"]: i for i, m in enumerate(ms)} for cat, ms in problem.pool.items()}
    chrom = np.zeros(N_DAYS * N_SLOTS, dtype=int)
    order = {"아침": 0, "점심": 1, "저녁": 2}
    for r in records:
        d = int(re.sub(r"\D", "", str(r["일차"])) or 1) - 1
        mi = order.get(r["끼니"], 0)
        for s, (slot, cat) in enumerate(SLOT_CATS):
            chrom[d * N_SLOTS + mi * 6 + s] = idx[cat].get(r.get(slot), 0)
    return chrom


def _harmony_summary(problem, chrom):
    h = problem.meal_harmony(chrom)
    if h is None:
        return None
    from .harmony import load_model
    m = load_model()
    v = m.get("validation") or {}
    c = np.asarray(chrom, dtype=int).reshape(N_DAYS * 3, 6)
    n = [len(problem.pool[cat]) for cat in ("국", "주찬", "부찬")]
    sim, js = problem.harmony.style_similarity(c[:, 1] % n[0], c[:, 2] % n[1], c[:, 3] % n[2], c[:, 4] % n[2],
                                               np.tile(np.arange(3), N_DAYS))
    return {"mean": round(float(h.mean()), 3), "low_meals": int((h < 0.4).sum()),
            "style_similarity": round(sim, 3), "style_js": round(js, 4), "objective": round(problem.harmony_objective(chrom), 3),
            "model": {"facility": m.get("facility"), "n_meals": m.get("n_meals"), "period": m.get("period"),
                      "auc": v.get("auc"), "ref_real_mean": m.get("ref_real_mean"), "ref_random_mean": m.get("ref_random_mean")}}


_RECIPE_INGS = None


def cost_coverage(menus: list, budget_per_meal: float, top: int = 40) -> dict:
    """[2026-11-26 · 11-28 공급사 가격] 식단 비용의 가격 정보 점검 — 가격이 없는 식재료를 먼저 보여 준다.
    가격이 없는 재료는 0원으로 계산되므로(값을 채워 넣지 않음) 식단 비용이 실제보다 낮게 나온다.
      · missing      : 이 식단에서 가격을 못 찾은 원재료 (나온 끼니 수 많은 순)
      · menus_*      : 고유 메뉴 중 모든 재료에 가격이 있는 메뉴 수
      · meal_cost    : 끼니당 재료비 (가격 있는 재료만 합한 값, 배식 비율 적용, 원)
      · price_source : supplier(공급사 최저가, price_date 기준) | legacy(예전 소매 시세)"""
    if PRICE_INFO.get("source") != "supplier":
        return _cost_coverage_legacy(menus, budget_per_meal, top)
    seen: dict = {}
    for m in menus:
        n = str((m or {}).get("menu_name") or "")
        if not n or n.startswith("-("):
            continue
        d = seen.setdefault(n, {"m": m, "c": 0})
        d["c"] += 1
    miss, priced, cov_p, cov_t = {}, 0, 0.0, 0.0
    for name, d in seen.items():
        m, c = d["m"], d["c"]
        lack = m.get("cost_missing") or []
        priced += not lack
        ings = m.get("ingredients") or {}
        cov_p += float(m.get("cost_priced_g") or 0) * c
        cov_t += float(m.get("cost_total_g") or 0) * c
        for ing in lack:
            x = miss.setdefault(ing, {"재료": ing, "끼니수": 0, "사용량_g": 0.0, "메뉴": [],
                                      "추정": (m.get("cost_estimated") or {}).get(ing) or "0원"})
            x["끼니수"] += c
            x["사용량_g"] += float(ings.get(ing) or 0) * c
            if len(x["메뉴"]) < 5 and name not in x["메뉴"]:
                x["메뉴"].append(name)
    rows = sorted(miss.values(), key=lambda d: (-d["끼니수"], -d["사용량_g"]))
    for d in rows:
        d["사용량_g"] = round(d["사용량_g"], 1)
    n_meals = max(1, len(menus) // 6)
    return {"budget_per_meal": int(budget_per_meal),
            "meal_cost": round(sum(float((m or {}).get("cost") or 0) for m in menus) / n_meals),
            "menus_total": len(seen), "menus_priced": priced,
            "n_missing": len(rows), "missing": rows[:top], "no_recipe": [],
            "price_source": "supplier", "price_date": PRICE_INFO.get("date"),
            "excluded": PRICE_INFO.get("excluded") if PRICE_INFO.get("exclude_unpriced") else None,
            "coverage_pct": round(cov_p / cov_t * 100, 1) if cov_t else None,
            "imputed": bool(PRICE_INFO.get("impute")),
            "price_label": f"공급사 최저가 (현대그린푸드·사조푸디스트, {PRICE_INFO.get('date') or '날짜 미상'} 기준)"}


def _cost_coverage_legacy(menus: list, budget_per_meal: float, top: int = 40) -> dict:
    """공급사 가격을 못 읽었을 때 — 예전 소매 시세(ingredient_prices.json) 기준 점검"""
    global _RECIPE_INGS
    from .build_pool import default_paths, load_prices, price_per_g
    if _RECIPE_INGS is None:
        from .inventory import recipe_ingredients
        _RECIPE_INGS = recipe_ingredients()
    prices = load_prices(default_paths()["prices"])
    names = [str(m.get("menu_name") or "") for m in menus if m]
    names = [n for n in names if n and not n.startswith("-(")]
    cnt: dict = {}
    for n in names:
        cnt[n] = cnt.get(n, 0) + 1
    miss, no_recipe, priced = {}, [], 0
    for name, c in cnt.items():
        rec = _RECIPE_INGS.get(name)
        if not rec:
            no_recipe.append(name)
            continue
        lack = [ing for ing in rec if price_per_g(prices, ing) is None]
        priced += not lack
        for ing in lack:
            d = miss.setdefault(ing, {"재료": ing, "끼니수": 0, "사용량_g": 0.0, "메뉴": []})
            d["끼니수"] += c
            d["사용량_g"] += float(rec[ing] or 0) * c
            if len(d["메뉴"]) < 5 and name not in d["메뉴"]:
                d["메뉴"].append(name)
    rows = sorted(miss.values(), key=lambda d: (-d["끼니수"], -d["사용량_g"]))
    for d in rows:
        d["사용량_g"] = round(d["사용량_g"], 1)
    n_meals = max(1, len(menus) // 6)
    why = PRICE_INFO.get("error")
    return {"budget_per_meal": int(budget_per_meal),
            "meal_cost": round(sum(float(m.get("cost") or 0) for m in menus if m) / n_meals),
            "menus_total": len(cnt) - len(no_recipe), "menus_priced": priced,
            "n_missing": len(rows), "missing": rows[:top], "no_recipe": no_recipe[:20],
            "price_source": "legacy", "price_date": None,
            "price_label": "예전 소매 시세 (ingredient_prices.json)" + (f" — 공급사 가격을 읽지 못함: {why}" if why else "")}


def plan_metrics(problem, chrom, F_front=None, F_all=None, inv_model=None) -> dict:
    f = problem._eval_one(chrom)
    menus = problem.effective_menus(chrom)
    out = {
        "selected": {"f1_영양": round(f[0], 4), "f2_비용": round(f[1], 4),
                     "f3_다양성": round(f[2], 4), "f4_조화": round(f[3], 4)},
        "objective_parts": problem.objective_parts(chrom),
        "nutrition_breakdown": {k: round(v, 4) for k, v in problem.nutrition_breakdown(menus).items() if v >= 0.001},
        # [2026-11-24] 분해표는 f1 과 같은 계산(개선안 가중치 포함) — 합이 f1 과 같아야 한다
        "nutrition_breakdown_check": {"f1": round(f[0], 6), "sum": round(sum(problem.nutrition_breakdown(menus).values()), 6),
                                      "weights": dict(getattr(problem.constraint, "nutrient_weight", None) or {})},
        "harmony": _harmony_summary(problem, chrom),
        "pattern": problem.pattern_breakdown(chrom),
    }
    try:
        out["cost_coverage"] = cost_coverage(menus, problem.budget / (N_DAYS * 3))
    except Exception as e:                       # 가격 점검이 실패해도 식단 설계는 계속
        out["cost_coverage"] = {"error": str(e)[:200]}
    if F_front is not None and len(F_front):
        m = evaluate_front(F_front)
        out["front"] = {"hv": m["hv_norm"], "spacing": m["spacing"], "n_nondom": m["n_nondom"],
                        "f1_min": round(float(F_front[:, 0].min()), 4),
                        "f1_pass_rate": round(float((F_all[:, 0] <= 0.3).mean() * 100), 1) if F_all is not None else None}
    if inv_model is not None:
        U = inv_model.daily_usage_chrom(chrom, DAILY_SLOTS, N_SLOTS)
        out["inventory_unused"] = round(inv_model.unused_score(U), 3)
        rep = inv_model.report(U)
        out["inventory"] = json.loads(rep.to_json(orient="records", force_ascii=False))
    return out


# ══════════════════════════════════════════════════════════════
# [2026-10-28] 반복 메뉴 보정 — 최적화 뒤 남은 '3일 안 반복'을 같은 분류의 다른 메뉴로 바꿈
#   최적화(f4)는 반복을 벌점으로만 다뤄 영양(f1)과 맞바꿀 수 있으므로, 가까운 반복은 결정적으로 정리한다.
#   후보: 같은 분류 · 앞뒤 3일 안에 안 나온 메뉴 · 한그릇 여부 같음 · 다진찬 적합도가 나빠지지 않음
#   선택: 그날 영양 위반이 가장 적고(허용 +0.05) 비용·선호가 비슷한 메뉴
# ══════════════════════════════════════════════════════════════
REPAIR_WINDOW = 9          # 앞뒤 9끼(3일)
REPAIR_SLOTS  = (1, 2, 3, 4)   # 국 · 주찬 · 부찬1 · 부찬2 (김치는 종류가 적어 제외)
_TEX = {"적합": 0, "주의": 1, "부적합": 2}


def _day_violation(problem, menus, day):
    from .problem import MEAL_SETS, NUTRIENTS
    c = problem.constraint
    v, dsum = 0.0, {k: 0.0 for k in NUTRIENTS}
    dm = menus[day * N_SLOTS:(day + 1) * N_SLOTS]
    for slots in MEAL_SETS.values():
        mn = {k: sum((dm[s].get(k, 0) or 0) for s in slots) for k in NUTRIENTS}
        for k, val in mn.items():
            lo, hi = getattr(c, f"{k}_min", None), getattr(c, f"{k}_max", None)
            if lo and val < lo: v += 0.6 * (lo - val) / lo / 3
            if hi and val > hi: v += 0.6 * (val - hi) / hi / 3
            dsum[k] += val
    for k, val in dsum.items():
        lo, hi = getattr(c, f"daily_{k}_min", None), getattr(c, f"daily_{k}_max", None)
        if lo and val < lo: v += 0.4 * (lo - val) / lo
        if hi and val > hi: v += 0.4 * (val - hi) / hi
    return v


def repair_repeats(problem, chrom, window: int = REPAIR_WINDOW, tol: float = 0.05):
    """→ (보정한 염색체, [변경 기록])"""
    from .problem import WHITELIST
    chrom = np.array(chrom, dtype=int).copy()
    pool = problem.pool
    n_meals = N_DAYS * 3
    changes = []

    def names_at(menus, t):
        return [menus[t * 6 + k]["menu_name"] for k in range(1, 6)]

    menus = problem.effective_menus(chrom)
    for t in range(n_meals):
        day, mi = divmod(t, 3)
        for k in REPAIR_SLOTS:
            gi = day * N_SLOTS + mi * 6 + k
            cur = menus[t * 6 + k]
            nm = cur["menu_name"]
            if nm in WHITELIST or nm.startswith("-("):
                continue
            before = {n for u in range(max(0, t - window), t) for n in names_at(menus, u)}
            if nm not in before:
                continue
            near = {n for u in range(max(0, t - window), min(n_meals, t + window + 1)) for n in names_at(menus, u)}
            _, cat = DAILY_SLOTS[mi * 6 + k]
            base_v = _day_violation(problem, menus, day)
            best = None
            for j, cand in enumerate(pool[cat]):
                cn = cand["menu_name"]
                if cn in near or cn in WHITELIST or bool(cand.get("one_dish")) != bool(cur.get("one_dish")):
                    continue
                if _TEX.get(cand.get("texture"), 0) > _TEX.get(cur.get("texture"), 0):
                    continue
                trial = list(menus)
                trial[t * 6 + k] = cand
                v = _day_violation(problem, trial, day)
                key = (round(v, 4), abs((cand.get("cost") or 0) - (cur.get("cost") or 0)) / 1000,
                       -(cand.get("preference_score") or 0.7))
                if best is None or key < best[0]:
                    best = (key, j, cand, v)
            if best and best[3] <= base_v + tol:
                chrom[gi] = best[1]
                menus[t * 6 + k] = best[2]
                changes.append({"일차": f"{day + 1}일", "끼니": MEAL_NAMES[mi], "칸": ["밥", "국", "주찬", "부찬1", "부찬2", "김치"][k],
                                "기존": nm, "변경": best[2]["menu_name"], "영양위반_변화": round(best[3] - base_v, 4)})
    return chrom, changes


# ══════════════════════════════════════════════════════════════
# ④⑤ 개인화 · 배식
# ══════════════════════════════════════════════════════════════
def _reason_key(w: str) -> str:
    """대체 사유 문구 → 집계용 이름 ('안전(알레르기: 갑각류): 메뉴' → '안전(알레르기: 갑각류)')"""
    if w.startswith("안전(") and "):" in w:
        return w[:w.index("):") + 1]
    return w.split(":")[0]


def ps_begin(pool, records, profiles, inv_model=None, product_scores=None) -> dict:
    """[개인화·배식] 공용 상태 준비 — 시설 그래프(workflow.py)의 meal_form 노드가 시작, assemble 노드에서 정리"""
    from . import substitute_agent as SA
    key = uuid.uuid4().hex[:8]
    registry.put(f"patients_{key}", profiles)
    registry.put(f"constraint_{key}", BaseStandard())
    SA._PROD_SCORES = dict(product_scores or {})          # 시설 제품 선호 점수 (없으면 0.7)
    return {"key": key, "pool": pool, "records": records, "profiles": profiles, "inv_model": inv_model}


def ps_end(ps: dict):
    registry._STORE.pop(f"patients_{ps['key']}", None)
    registry._STORE.pop(f"constraint_{ps['key']}", None)


def ps_meal_form(ps: dict, progress=None) -> dict:
    """식사형태(죽·백김치 등) 적용"""
    from .meal_form import build_meal_form
    if progress: progress("식사형태(죽·백김치) 적용")
    records, key = ps["records"], ps["key"]
    mf = build_meal_form(records, ps["profiles"], ps["inv_model"])
    state = {"df_menu_records": records, "df_menu_columns": list(records[0].keys()), "pool": ps["pool"],
             "patients_key": f"patients_{key}", "constraint_key": f"constraint_{key}",
             "meal_form_overrides": mf["overrides"], "meal_form_items": mf["items"], "preference_weights": {}}
    return {**ps, "mf": mf, "state": state}


def ps_substitute(ps: dict, progress=None) -> dict:
    """개인 대체찬"""
    from . import substitute_agent as SA
    if progress: progress("대체찬 산출")
    mf = ps["mf"]
    sub = SA.substitute_agent(ps["state"])
    personal = {k: dict(v) for k, v in mf["overrides"].items()}
    for k, ch in (sub.get("personal_menus") or {}).items():
        personal.setdefault(k, {}).update(ch)
    sub_products = {**(sub.get("sub_products") or {}), **mf["items"]}
    return {**ps, "sub": sub, "personal": personal, "sub_products": sub_products}


def _program_info() -> dict:
    """[2026-12-03] 이 설계에 쓴 실증 프로그램 설정 (이름·버전·설정 해시) + 공통 식단 기준 메모"""
    from . import program
    from .base_standard import BaseStandard
    out = program.info()
    out["base_standard_note"] = BaseStandard().program_note
    return out


def ps_personalize(ps: dict, progress=None) -> dict:
    """[2026-12-01] 개인화(대체찬 + 배식량) — 기본은 정확해(personalize_exact, M3)
    DIET_PERSONALIZE=heuristic 이거나 정확해가 실패하면 기존 방식(대체찬 탐욕 → 배식량 국소탐색)"""
    from . import personalize_exact as PE
    if PE.MODE != "heuristic":
        try:
            if progress: progress("개인화(정확해: 배식량·대체찬·포장 동시 결정)")
            return PE.personalize(ps, progress)
        except Exception as e:                       # 정확해 실패가 설계 전체를 멈추지 않게
            print(f"[개인화] 정확해 실패 → 기존 방식으로 대체: {type(e).__name__}: {e}")
            out = ps_substitute(ps, progress)
            return {**out, "personalizer": {"method": "heuristic", "fallback": True, "error": f"{type(e).__name__}: {str(e)[:200]}"}}
    out = ps_substitute(ps, progress)
    return {**out, "personalizer": {"method": "heuristic", "fallback": False}}


def ps_serve(ps: dict, progress=None) -> dict:
    """개인 배식률 (정확해가 정한 칸별 배식 단계가 있으면 그대로 — serving_pre)"""
    from .serving_agent import serving_agent
    records = ps["records"]
    if progress: progress("개인별 배식량 계산 0/%d끼" % len(records))
    cb = (lambda i, n: progress(f"개인별 배식량 계산 {i}/{n}끼")) if progress else None
    serving = serving_agent({**ps["state"], "personal_menus": ps["personal"], "sub_products": ps["sub_products"],
                             "serving_pre": ps.get("serving_pre"), "progress_cb": cb})["serving_map"]
    return {**ps, "serving": serving}


def personalize_and_serve(pool, records, profiles, meta, inv_model=None, product_scores=None, progress=None,
                          inventory=None) -> dict:
    """식사형태 → 대체찬 → 배식률 → 결과 정리 (시설 그래프 밖에서 쓸 때: 식단 수정 후 다시 계산 등)"""
    ps = ps_begin(pool, records, profiles, inv_model, product_scores)
    try:
        ps = ps_serve(ps_personalize(ps_meal_form(ps, progress), progress), progress)
    finally:
        ps_end(ps)
    return ps_assemble(ps, meta, progress, inventory)


def ps_assemble(ps: dict, meta: dict, progress=None, inventory=None) -> dict:
    """배식표·충족 요약·대체찬 지침·발주·어르신별 요약으로 정리"""
    pool, records, profiles = ps["pool"], ps["records"], ps["profiles"]
    serving, personal, sub, mf = ps["serving"], ps["personal"], ps["sub"], ps["mf"]

    # ── 개인 배식표 (어르신별) ──
    by_res = defaultdict(list)
    from . import program as _prog
    prof_by = {p.name: p for p in profiles}
    order = {"아침": 0, "점심": 1, "저녁": 2}
    rec_idx = {(r["일차"], r["끼니"]): r for r in records}
    for k, v in serving.items():
        eid, day, meal = k.split("||")
        base = rec_idx.get((day, meal), {})
        ch = personal.get(k, {})
        menus = {s: ch.get(s, base.get(s)) for s, _ in SLOT_CATS}
        # [12/3] 물성 표기: 메뉴명 뒤 식사형태 (밥: _죽·_갈죽 / 주찬·부찬·김치: _다진찬·_갈찬) — 제품(고령친화식품)은 그대로
        _p = prof_by.get(eid)
        shown = {s: (f"{nm}{_prog.texture_suffix(_p, s)}" if (nm and _p is not None and not str(nm).startswith("-(")
                                                         and not (ps["sub_products"].get(nm) or {}).get("is_product")
                                                         and not str(nm).endswith(_prog.texture_suffix(_p, s) or "\0")
                                                         and not (s == "밥" and re.search(r"(죽|미음)", str(nm)))) else nm)
                 for s, nm in menus.items()}
        by_res[eid].append({"일차": day, "끼니": meal, "메뉴": menus, "메뉴표기": shown,
                            "대체": [s for s in ch if s not in ("밥", "김치") or (ps["sub_products"].get(ch[s]) or {}).get("is_product")],
                            "식사형태변경": [s for s in ch if s in ("밥", "김치") and not (ps["sub_products"].get(ch[s]) or {}).get("is_product")],
                            **{x: v.get(x) for x in ("밥", "국", "주찬", "부찬1", "부찬2", "김치", "ratio", "예상열량", "예상단백질",
                                                    "예상나트륨", "예상탄수화물", "예상지방", "예상당류", "예상포화지방", "예상식이섬유", "예상칼륨",
                                                    "열량OK", "단백질OK", "나트륨OK", "식이섬유OK", "칼륨OK", "탄수화물OK", "칸별비율", "조정결과", "기준미충족")}})
    for eid in by_res:
        by_res[eid].sort(key=lambda x: (int(re.sub(r"\D", "", x["일차"]) or 0), order.get(x["끼니"], 9)))

    # ── 배식 기준 충족 요약 ──
    tot = defaultdict(int)
    per_res = {}
    for eid, rows in by_res.items():
        c = defaultdict(int)
        for x in rows:
            c["끼니"] += 1
            c["열량OK"] += x["열량OK"] == "✅"; c["단백질OK"] += x["단백질OK"] == "✅"; c["나트륨OK"] += x["나트륨OK"] == "✅"
            c["조정불가"] += str(x["조정결과"]).startswith("조정불가")
            for k3 in ("식이섬유OK", "칼륨OK", "탄수화물OK"):          # [2026-11-10] 배식률 목표 영양소
                c[k3] += x.get(k3) == "✅"
        per_res[eid] = dict(c)
        for k2, v2 in c.items():
            tot[k2] += v2

    # ── [2026-12-01] 최종 검증: 당뇨·고혈압 = 끼니마다 식단형 식사관리식품 규격 · 그 외 = 하루 KDRI 2025 · 신장질환 제외 ──
    # ── [2026-12-03] 질환 간식 (실증 프로그램 설정 snacks.per_day) — 하루 영양에 포함 ──
    snacks = None
    try:
        from . import snacks as SN
        snacks = SN.plan(records, profiles, pool, _prog.active().get("snacks") or {})
        if snacks:
            n_ = sum(1 for rows in snacks["by_resident"].values() for x in rows if x.get("menu"))
            print(f"  [간식] 하루 {len(snacks['times'])}회 · {n_}건 · 묶음 {len(snacks['groups'])}개")
    except Exception as e:
        print(f"[간식] 계획 실패: {type(e).__name__}: {e}")
        snacks = None

    from .final_check import check as final_check
    final = final_check(dict(by_res), profiles, snacks=snacks)

    # ── [2026-12-01] 영양 품질: 전체 영양성분 · NAR/MAR · DDS (공통 식단 1인분 · 어르신별 개별 식단) ──
    quality = None
    try:
        from .nutrition_quality import assess_design
        pidx_q = {(c, m["menu_name"]): m for c, ms in pool.items() for m in ms}
        sp_q = ps.get("sub_products") or {}
        resolve = lambda s, nm: pidx_q.get(({"부찬1": "부찬", "부찬2": "부찬"}.get(s, s), nm)) or sp_q.get(nm)
        quality = assess_design(records, pool, dict(by_res), profiles, meta, resolve, snacks=snacks)
    except Exception as e:                                  # 품질 계산 실패가 설계 결과를 막지 않게
        print(f"[영양 품질] 계산 실패: {type(e).__name__}: {e}")

    # ── 대체찬 지침 · 발주 · 제품 합계 · 입소자별 요약 ──
    subs = []
    for s in sub.get("substitutions") or []:
        subs.append({**s, "elderly_id": s["name"], "display_name": meta.get(s["name"], {}).get("display_name", s["name"])})
    # 배식량 조정까지 마친 그 끼니의 최종 영양 (배식 에이전트가 계산하는 열량·단백질·나트륨)
    srv_idx = {(eid, x["일차"], x["끼니"]): x for eid, rows in by_res.items() for x in rows}
    for s in subs:
        x = srv_idx.get((s["elderly_id"], s["day"], s["meal"]))
        if x and s.get("nut") is not None:
            s["nut"]["served"] = {"energy": x.get("예상열량"), "protein": x.get("예상단백질"), "sodium": x.get("예상나트륨"),
                                  "fiber": x.get("예상식이섬유"), "potassium": x.get("예상칼륨"), "carb": x.get("예상탄수화물"),
                                  "fat": x.get("예상지방"), "sugar": x.get("예상당류"),
                                  "result": x.get("조정결과"), "portions": x.get("칸별비율")}
    dn = lambda d: int(re.sub(r"\D", "", str(d)) or 0)
    subs.sort(key=lambda s: (dn(s["day"]), order.get(s["meal"], 9), s["display_name"]))
    orders = defaultdict(lambda: {"인분": 0, "총량(g)": 0.0})
    totals = defaultdict(lambda: {"인분": 0, "총량(g)": 0.0})
    for s in subs:
        o = orders[(s["day"], s["product"])]; o["인분"] += 1; o["총량(g)"] += s["grams"] or 0
        o["업체"] = s["maker"]; o["규격단계"] = s["stage"]
        t = totals[s["product"]]; t["인분"] += 1; t["총량(g)"] += s["grams"] or 0; t["업체"] = s["maker"]
    order_rows = [{"일차": d, "제품": p, **v, "총량(g)": round(v["총량(g)"])}
                  for (d, p), v in sorted(orders.items(), key=lambda x: (dn(x[0][0]), x[0][1]))]
    total_rows = [{"제품": p, **v, "총량(kg)": round(v["총량(g)"] / 1000, 2)}
                  for p, v in sorted(totals.items(), key=lambda x: -x[1]["인분"])]
    for t in total_rows:
        t.pop("총량(g)", None)
    sub_by_res = defaultdict(lambda: {"건수": 0, "사유": defaultdict(int)})
    for s in subs:
        q = sub_by_res[s["elderly_id"]]; q["건수"] += 1
        for w in s["reason"].split(" / "):
            q["사유"][_reason_key(w)] += 1
    reason_tot = defaultdict(int)
    for s in subs:
        for w in s["reason"].split(" / "):
            reason_tot[_reason_key(w)] += 1

    # 대체 판단 기준(개인 영양 기준)은 어르신마다 같으므로 대체찬마다 두지 않고 어르신 정보로 옮긴다 (결과 크기 절약)
    sub_limits = {}
    for s in subs:
        lim = (s.get("nut") or {}).pop("limits", None)
        if lim is not None:
            sub_limits.setdefault(s["elderly_id"], lim)
    residents = []
    for p in profiles:
        m = meta[p.name]
        from . import program as _prog
        _t = _prog.resident_type(p)
        residents.append({"elderly_id": p.name, **m, "program_type": _t["label"], "program_group": _t["group"],
                          "substitutions": sub_by_res[p.name]["건수"],
                          "reasons": dict(sub_by_res[p.name]["사유"]), "serving": per_res.get(p.name, {}),
                          "final_check": {k: v for k, v in (final["residents"].get(p.name) or {}).items() if k != "fails"},
                          "sub_limits": sub_limits.get(p.name)})
    # ── 주간 발주 (식재료 · 고령친화식품) ──
    from .purchase import weekly_purchase
    if progress: progress("주간 발주량 계산")
    products = json.load(open(os.path.join(DATA_DIR, "products.json"), encoding="utf-8"))
    purchase = weekly_purchase(dict(by_res), pool, subs, products, inventory, n_days=N_DAYS)
    daily_usage = purchase.pop("daily_usage", {})

    return {
        "purchase": purchase, "daily_usage": daily_usage,
        "safety_flags": [{**f_, "display_name": meta.get(f_["elderly_id"], {}).get("display_name", f_["elderly_id"])}
                         for f_ in (sub.get("safety_flags") or [])],
        "substitutions": subs, "orders": order_rows, "product_totals": total_rows, "porridge": mf["porridge"],
        "residents": residents, "servings": dict(by_res),
        "serving_summary": dict(tot), "substitution_reasons": dict(reason_tot),
        "final_check": final,
        "program": _program_info(),
        "snacks": __import__("diet.snacks", fromlist=["strip"]).strip(snacks) if snacks else None,
        "personalizer": ps.get("personalizer") or {"method": "heuristic"},
        "nutrition_quality": quality,
    }


# ══════════════════════════════════════════════════════════════
# 전체 실행
# ══════════════════════════════════════════════════════════════
def run_design(residents, assessments, settings, inventory=None, preference=None,
               preset="standard", seed=42, progress=None, ehr=None, selector="llm", reviewer="llm",
               refiner="llm", agent_mode="rule", facility_plan: dict | None = None, budget_per_meal=None) -> dict:
    """→ 결과 dict (menu, metrics, personalization…)
    facility_plan = 시설 개선안 반영 지시 (diet/facility_plan.from_priorities) — 공통 식단 최적화에 가중치·선호로 반영
    selector = "llm" (파레토 후보 중 AI 영양사가 선택, 실패·미설정 시 규칙) | "rule" (균형점 규칙)
    reviewer = "llm" (AI 식단 검토자가 어색한 칸 교체 제안 → 코드 검증 후 반영) | off (검토 안 함)
    refiner  = "llm" (Stage 2 AI 임상 영양사 어르신별 종합 판단) | off (Stage 1 종합 규칙만)
    agent_mode = "llm" (Stage 1 영역 전문가가 근거 검색 후 판단·인용) | rule (규칙 선별만)"""
    # [2026-11-11] 전체 흐름 = LangGraph 시설 그래프 (diet/workflow.py) — 어르신 개인화는 Send 로 개인화 그래프(agents/graph.py)
    #   langgraph 가 없거나 DIET_LANGGRAPH=0 이면 같은 노드 함수를 순서대로 (계산 결과는 같음)
    from . import workflow as WF
    inp = {"residents": residents, "assessments": assessments, "settings": settings, "inventory": inventory,
           "preference": preference, "preset": preset, "seed": seed, "ehr": ehr, "selector": selector,
           "reviewer": reviewer, "refiner": refiner, "agent_mode": agent_mode, "facility_plan": facility_plan,
           "budget_per_meal": budget_of(budget_per_meal)}
    judge = None
    if agent_mode == "llm":
        from .agents.llm_agent import make_judge
        judge = make_judge()
    with LOCK:
        if WF.available() and os.getenv("DIET_LANGGRAPH", "1") != "0":
            return WF.run(inp, progress, judge=judge)
        return WF.run_sequential(inp, progress, judge=judge)


def redo_personalization(menu: list, residents, assessments, settings, inventory=None, preference=None, progress=None,
                         ehr=None, refiner="off", prev_assessments: dict | None = None, agent_mode="rule",
                         budget_per_meal=None):
    """영양사가 식단표를 고친 뒤: 지표·개인화·배식만 다시 계산 (최적화는 다시 돌리지 않음)
    prev_assessments = 고치기 전 설계의 assessments → Stage 2 결과를 그대로 재사용 (평가가 같으면 LLM 다시 안 부름)"""
    from .inventory import InventoryModel
    with LOCK:
        profiles, meta, skipped = build_profiles(residents, assessments, settings, ehr)
        prev = {k: v.get("refine") for k, v in (prev_assessments or {}).items() if isinstance(v, dict) and v.get("refine")}
        agent_json = apply_agents(profiles, progress, refiner, prev, agent_mode=agent_mode)
        _sync_meta(profiles, meta)
        pref = preference or {}
        pool = load_pool(pref.get("pool_scores"), exclude_unpriced=False)   # 고친 식단의 메뉴가 빠지지 않게
        inv = inventory_from_rows((inventory or {}).get("items"), (inventory or {}).get("start_date"))
        inv_model = InventoryModel(pool, inv, len(profiles)) if inv else None
        problem = MealPlanProblem(pool, BaseStandard(), budget_of(budget_per_meal), inventory=inv_model, harmony=harmony_table(pool))
        chrom = records_to_chrom(problem, menu)
        records = menu_records(problem, chrom)
        metrics = plan_metrics(problem, chrom, None, None, inv_model)
        pers = personalize_and_serve(pool, records, profiles, meta, inv_model, pref.get("product_scores"), progress, inv)
        return {"menu": records, "metrics": metrics, "skipped": skipped, "n_residents": len(profiles),
                "assessments": agent_json, **pers}


# ══════════════════════════════════════════════════════════════
# 시설 선호도 (잔반 기록 → 메뉴·제품 점수)
# ══════════════════════════════════════════════════════════════
def waste_from_assessments(assessments: dict, residents: list) -> pd.DataFrame:
    """care_assessments.features.meal_log(목측 잔반 → 섭취율) → facility_preference 입력 표"""
    forms = {r["id"]: r.get("meal_form") for r in residents}
    rows = []
    for eid, a in assessments.items():
        f = (a or {}).get("features") or {}
        log = f.get("meal_log") or []
        try:
            base = pd.to_datetime(f.get("survey_start")).normalize().tz_localize(None)
        except Exception:
            base = pd.Timestamp.today().normalize()
        if pd.isna(base):
            base = pd.Timestamp.today().normalize()
        form = forms.get(eid) or f.get("meal_form") or ""
        for cell in log:
            if cell.get("meal") not in MEAL_NAMES:
                continue
            day = int(cell.get("day") or 1)
            for it in cell.get("items") or []:
                cat = SURVEY_SLOT.get(it.get("slot"))
                name = it.get("name")
                if not cat or not name or it.get("rate") is None:
                    continue
                name = re.sub(r"_HS$", "", str(name)).replace("죽:", "")
                rows.append({"일자": base + pd.Timedelta(days=day - 1), "식사": cell["meal"], "음식명": name,
                             "구분": cat, "섭취율": float(it["rate"]) / 100, "기존식사형태": form, "elderly_id": eid})
    return pd.DataFrame(rows)


def refresh_preference(assessments: dict, residents: list) -> dict:
    from . import facility_preference as FP
    from .substitute_agent import load_products
    with LOCK:
        waste = waste_from_assessments(assessments, residents)
        if waste.empty:
            raise ValueError("잔반(섭취율) 기록이 있는 평가가 없습니다. 영양 조사 후 평가를 실행하세요.")
        FP.MIN_RESIDENTS = 3
        raw = json.load(open(ensure_pool(), encoding="utf-8"))
        raw = {c: ms for c, ms in raw.items() if c in dict(SLOT_CATS).values()}   # 간식은 식단 칸이 아니므로 제외
        res = FP.fit_scores(raw, waste, load_products(), verbose=False)
        obs = res["obs"].copy()
        obs["시설점수"] = [res["pool"].get(n) for n in obs.index]
        try:
            cv = json.loads(FP.cross_validate(waste).to_json(orient="records", force_ascii=False))
        except Exception:
            cv = []
        served = obs.reset_index().rename(columns={"index": "음식명", "y": "관측섭취율", "n": "가중배식횟수"})
        served = served.rename(columns={served.columns[0]: "음식명"})
        report = {
            "n_records": int(len(waste)), "n_menus_observed": int(len(obs)),
            "n_residents": int(waste["elderly_id"].nunique()), "facility_mean": round(res["model"].mu, 3),
            "period": [str(waste["일자"].min().date()), str(waste["일자"].max().date())],
            "served": json.loads(served[["음식명", "구분", "배식횟수", "관측섭취율", "시설점수"]].round(3)
                                 .sort_values("시설점수").to_json(orient="records", force_ascii=False)),
            "effects": json.loads(res["model"].effects().to_json(orient="records", force_ascii=False)),
            "products": sorted([{"제품": k, "예측점수": v} for k, v in res["product"].items()], key=lambda x: -x["예측점수"]),
            "cv": cv,
        }
        return {"pool_scores": res["pool"], "product_scores": res["product"], "report": report}


def menu_options() -> dict:
    """식단표 수정용 후보 메뉴 목록 {카테고리: [메뉴명…]}"""
    pool = json.load(open(ensure_pool(), encoding="utf-8"))
    return {cat: sorted(m["menu_name"] for m in ms) for cat, ms in pool.items()}
