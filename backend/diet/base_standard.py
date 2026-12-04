"""
base_standard.py  ─  기본 일반식 영양 기준 (일반 노인, KDRI)
=============================================================
[구조]  ① 기본 일반식: 시설 전체가 같은 식단 → '일반 노인' 기준으로 최적화 (이 파일)
        ② 질환·식사형태: 입소자별 개인 기준(patient_profile_final.py)으로 점검 후
           고령친화우수식품 대체찬으로 교체 (substitute_agent.py)

[근거]  한국인 영양소 섭취기준(KDRI) 75세 이상
  · 에너지: [2026-11-10] 에너지필요추정량 75세 이상 여 1,500 · 남 1,900 kcal/일의 ±10%
            → 하루 1,350~2,100kcal / 끼니 450~700kcal
            (이전 500~800kcal/끼 는 식약처 식단형 식사관리식품 규격 → 질환 어르신의 맞춤 단계에서 사용)
  · 비율 기준 산정용 기준 열량 ENERGY_REF = 2,000kcal/일
      (기존 2,400kcal 기준은 실제 식단 열량보다 높아 지방 하한 등이 과하게 잡혔음)
  · 단백질: 권장섭취량 75세↑ 남 60g · 여 50g → 하루 50g 이상 (끼니 1/3)
  · 지방: 에너지의 15~30%     · 포화지방: 7% 미만     · 총당류: 20% 이하
  · 나트륨: 만성질환위험감소섭취량 1,800mg/일 (sodium_config.py, 모든 고령자 공통)
  · 식이섬유: 충분섭취량(2025 KDRI) 75세↑ 여 25g · 남 30g → 하루 25g 이상
  · 칼륨: 기본 일반식에서는 제약하지 않음 (신장질환자는 오히려 제한 대상)
          → 하루 합계는 보고서에서 모니터링만
[2026-11-10] 영양 기준 2단계
  ① 공통(이 파일) = KDRI — 첫 최적화(NSGA-II). 맞춤 단계에서도 모든 어르신의 바닥 기준으로 함께 쓴다
     (diet/data/guideline_rules.json 의 kdri.* 와 같은 값 — 바꿀 때는 두 곳을 함께)
  ② 맞춤 = 질환이 있으면 식약처 식단형 식사관리식품 규격 + 학회 진료지침 → KDRI 공통까지 셋 중 가장 엄격한 값
     (agents/manager.synthesize → 배식량 조절·대체찬)
※ 모든 값은 아래 상수만 바꾸면 반영됩니다.
"""
from .sodium_config import DAILY_SODIUM_MAX, MEAL_SODIUM_MAX

BASE_MODE = "일반식"        # "일반식" | "최엄격"(기존: 모든 입소자 중 가장 엄격한 기준)

ENERGY_REF        = 2000   # kcal/일 — 비율 기준(지방·포화지방·당류) 환산용
ENERGY_MEAL       = (450, 700)   # [2026-11-10] KDRI 필요추정량 ±10% (이전 500~800)
ENERGY_DAILY      = (1350, 2100) # [2026-11-10] 1,500×0.9 ~ 1,900×1.1 (이전 1,500~2,400)
PROTEIN_DAILY_MIN = 50     # g/일
FAT_RATIO         = (0.15, 0.30)
SAT_FAT_RATIO_MAX = 0.07
SUGAR_RATIO_MAX   = 0.20
FIBER_DAILY_MIN   = 25     # g/일 — [2026-11-10] 2025 KDRI 충분섭취량 75세 이상 여 25 g (남 30 g)
CARB_DAILY_MAX    = 390    # g/일 (기존 유지)
POTASSIUM_DAILY_MIN = None # 기본 일반식에서는 제약 안 함 (값을 넣으면 적용)


class BaseStandard:
    """MealPlanProblem에 넣는 제약 객체 (FacilityConstraintAdapter와 같은 속성 이름)"""

    def __init__(self):
        E = ENERGY_REF
        fat_lo = E * FAT_RATIO[0] / 9
        fat_hi = E * FAT_RATIO[1] / 9
        sat_hi = E * SAT_FAT_RATIO_MAX / 9
        sug_hi = E * SUGAR_RATIO_MAX / 4

        # ── 끼니 기준 ─────────────────────────
        self.energy_min, self.energy_max = ENERGY_MEAL
        self.protein_min   = round(PROTEIN_DAILY_MIN / 3, 1)
        self.protein_max   = None
        self.fat_min       = round(fat_lo / 3, 1)
        self.fat_max       = round(fat_hi / 3, 1)
        self.sat_fat_max   = round(sat_hi / 3, 1)
        self.sugar_max     = round(sug_hi / 3, 1)
        self.sodium_max    = MEAL_SODIUM_MAX
        self.potassium_min = round(POTASSIUM_DAILY_MIN / 3) if POTASSIUM_DAILY_MIN else None
        self.fiber_min     = round(FIBER_DAILY_MIN / 3, 1)

        # ── 하루 기준 ─────────────────────────
        self.daily_energy_min, self.daily_energy_max = ENERGY_DAILY
        self.daily_protein_min   = PROTEIN_DAILY_MIN
        self.daily_fat_min       = round(fat_lo, 1)
        self.daily_fat_max       = round(fat_hi, 1)
        self.daily_sat_fat_max   = round(sat_hi, 1)
        self.daily_sugar_max     = round(sug_hi, 1)
        self.daily_sodium_max    = DAILY_SODIUM_MAX
        self.daily_potassium_min = POTASSIUM_DAILY_MIN
        self.daily_fiber_min     = FIBER_DAILY_MIN
        self.daily_carb_max      = CARB_DAILY_MAX

        self.program_note = None
        self._apply_program()

    def _apply_program(self):
        """[2026-12-03] 실증 프로그램 공통 식단 기준 — diabetes: 식약처 당뇨 식단형 식사관리식품 규격(끼니)과 비교해 더 엄격한 값
        (과천시 실증: 공통 식단 = 당뇨식, 당뇨 어르신은 대체찬 없이 공통 식단 그대로)"""
        try:                                             # [12/4] 영양 기준 V2 표가 있으면 공통 식단도 그 표로
            from . import program_standards as PS
            note = PS.apply_common(self)
            if note:
                self.program_note = note
                return
        except Exception as e:
            print(f"  [V2 공통 기준] 적용 실패 → 예전 기준: {e}")
        try:
            from . import program
            mode = program.active().get("base_standard")
        except Exception:
            return
        if mode != "diabetes":
            return
        from .final_check import meal_spec
        e_ref = ENERGY_REF / 3                                  # %E 를 g 으로 바꿀 끼니 기준 열량
        kcal = {"sugar": 4, "carb": 4, "protein": 4, "fat": 9, "sat_fat": 9}
        notes = []
        for nut, bound, val, unit, sec in meal_spec(["diabetes"]):
            v = val * e_ref / kcal[nut] if unit == "pctE" else val
            attr = f"{nut}_{bound}"
            cur = getattr(self, attr, None)
            new = (max(cur, v) if cur is not None else v) if bound == "min" else (min(cur, v) if cur is not None else v)
            if cur is None or abs(new - cur) > 1e-9:
                setattr(self, attr, round(new, 1))
                notes.append(f"{attr} {cur}→{round(new, 1)}")
                daily = f"daily_{attr}"
                if hasattr(self, daily) and nut not in ("energy",):
                    setattr(self, daily, round(new * 3, 1))
        if self.energy_min > self.energy_max:                  # 서로 어긋나면 당뇨 규격 범위를 따른다
            self.energy_min, self.energy_max = 500, 800
        self.daily_energy_min = max(self.daily_energy_min, self.energy_min * 3)
        self.daily_energy_max = min(self.daily_energy_max, self.energy_max * 3)
        self.program_note = "공통 식단 = 당뇨식 (일반식 KDRI + 식약처 당뇨 규격 중 엄격한 값): " + ", ".join(notes)

    def summary(self) -> str:
        return (f"[기본 일반식 기준] 끼니 열량 {self.energy_min}~{self.energy_max} | 단백질 ≥{self.protein_min}g | "
                f"지방 {self.fat_min}~{self.fat_max}g | 포화지방 ≤{self.sat_fat_max}g | 당류 ≤{self.sugar_max}g | "
                f"나트륨 ≤{self.sodium_max}mg | 식이섬유 " + (f"≥{self.fiber_min}g" if self.fiber_min else "제약 없음") + " | 탄수화물 " + (f"{self.carb_min}~{self.carb_max}g" if getattr(self, "carb_min", None) else "-") + " | 칼륨 "
                + (f"≥{self.potassium_min}mg" if self.potassium_min else "제약 없음(모니터링)"))
