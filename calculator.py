"""
JUTAKU calculation engine — derived from AM_CTC.xlsx (DM LOAN flow)
and AM_RENT.xlsx (DM RENT flow) workbooks.

All business rules, constants, and formulas are private to this module.
Callers receive result objects; no rates, multipliers, or intermediate
values leak into the user-facing message layer.
"""

import re
from datetime import date


# ── Private constants ────────────────────────────────────────────────────────

_UNIT_COST          = 6_848_000      # ₹68,48,000 — B17
_REQUIRED_LOAN      = 5_478_400      # 80% of ₹68,48,000 (20% DP plan) — B24/B25

_RATE_LOAN          = 0.071          # 7.1% p.a.  — DM LOAN / eligibility
_RATE_RENT          = 0.076          # 7.6% p.a.  — DM RENT EMI comparison

_TENURE_YEARS       = 30
_FOIR               = 0.50           # 50% fixed-obligation-to-income ratio
_IN_HAND_PCT        = 0.75           # 75% of monthly CTC → estimated in-hand

_HIKE_CYCLE_MONTHS  = 11             # Bengaluru rent hike every 11 months
_HIKE_RATE          = 0.10           # 10% per cycle

_POSSESSION_YEAR    = 2029
_POSSESSION_MONTH   = 5              # May 2029 (target = 31-May-2029)

# EMIs pre-confirmed against workbook values
_EMI_LOAN = 36_816.60    # loan = ₹54,78,400 @ 7.1%, 30 yr
_EMI_RENT = 38_681.60    # loan = ₹54,78,400 @ 7.6%, 30 yr


# ── Private helpers ───────────────────────────────────────────────────────────

def _months_to_possession(today: date = None) -> int:
    today = today or date.today()
    target = date(_POSSESSION_YEAR, _POSSESSION_MONTH, 31)
    months = (target.year - today.year) * 12 + (target.month - today.month)
    return max(months, 0)


def _rent_at_possession(monthly_rent: float) -> float:
    hike_cycles = _months_to_possession() // _HIKE_CYCLE_MONTHS
    return monthly_rent * (1 + _HIKE_RATE) ** hike_cycles


def _rent_till_possession(monthly_rent: float) -> float:
    """Total rent paid to landlord from today until possession (C9 in Calculator sheet)."""
    m = _months_to_possession()
    total, elapsed, block = 0.0, 0, 0
    while elapsed < m:
        block_months = min(_HIKE_CYCLE_MONTHS, m - elapsed)
        total += monthly_rent * (1 + _HIKE_RATE) ** block * block_months
        elapsed += block_months
        block += 1
    return round(total)


def _h21_h22(monthly_rent: float) -> tuple:
    """
    H21 (2B4) = (1 + SUMIF(I30:I59,"<0") / H60) × 100
    H22 (2B5) = H21 × B24/B17

    I30:I59 uses F-H convention (Rent_total − EMI_total per period).
    Negative only in year 1 when EMI > rent; positive from year 2 onward.
    H60 = SUM(H30:H59) = total EMI paid over all 30 periods.
    """
    m_to_possession = _months_to_possession()
    sum_neg = 0.0
    total_emi = 0.0
    months_elapsed = 0
    for yr in range(30):
        months_in_period = 6 if yr == 0 else 12
        abs_month = m_to_possession + months_elapsed
        hike_cycles = abs_month // _HIKE_CYCLE_MONTHS
        rent_snapshot = monthly_rent * (1 + _HIKE_RATE) ** hike_cycles
        excess = months_in_period * rent_snapshot - months_in_period * _EMI_RENT  # F-H
        if excess < 0:
            sum_neg += excess
        total_emi += months_in_period * _EMI_RENT
        months_elapsed += months_in_period
    h21 = round((1 + sum_neg / total_emi) * 100, 1)
    h22 = round(h21 * _REQUIRED_LOAN / _UNIT_COST, 1)
    return h21, h22


def _breakeven_year(monthly_rent: float, flow: str) -> int:
    """Year after possession (1-indexed) when projected rent overtakes the EMI."""
    emi = _EMI_RENT if flow == "RENT" else _EMI_LOAN
    rent_yr1 = _rent_at_possession(monthly_rent)
    hike = 0.08 if monthly_rent > 27_000 else 0.10
    for yr in range(1, 31):
        if rent_yr1 * (1 + hike) ** (yr - 1) >= emi:
            return yr
    return 30


def _loan_eligibility(annual_ctc: float) -> float:
    monthly_in_hand = (annual_ctc / 12) * _IN_HAND_PCT
    max_emi = monthly_in_hand * _FOIR
    r = _RATE_LOAN / 12
    n = _TENURE_YEARS * 12
    eligible = max_emi * (1 - (1 + r) ** (-n)) / r
    return round(eligible / 1_000) * 1_000


def _ctc_needed_for_required_loan() -> float:
    r = _RATE_LOAN / 12
    n = _TENURE_YEARS * 12
    emi = _REQUIRED_LOAN * r * (1 + r) ** n / ((1 + r) ** n - 1)
    return (emi / _FOIR / _IN_HAND_PCT) * 12


# ── Public result objects ─────────────────────────────────────────────────────

class RentAnalysis:
    """
    DM RENT — primary analysis after user provides monthly rent.
    Compares projected rent at possession to the JUTAKU EMI (7.6% rate).
    """
    def __init__(self, monthly_rent: float):
        self.monthly_rent = monthly_rent
        self.rent_at_possession = _rent_at_possession(monthly_rent)
        self.rent_till_possession = _rent_till_possession(monthly_rent)
        self.emi = _EMI_RENT
        self.coverage_pct = self.rent_at_possession / self.emi * 100
        self.monthly_gap = max(self.emi - self.rent_at_possession, 0)
        self.breakeven_yr = (
            _breakeven_year(monthly_rent, "RENT")
            if self.coverage_pct < 100
            else None
        )
        # H21=(1+SUMIF(I30:I59,"<0")/H60)×100, H22=H21×B24/B17
        self.loan_coverage_pct, self.home_ownership_pct = _h21_h22(monthly_rent)


class CtcEligibilityCheck:
    """
    DM RENT — follow-up check when user provides annual CTC
    after seeing their rent analysis.
    """
    def __init__(self, annual_ctc: float):
        self.annual_ctc = annual_ctc
        self.loan_eligible = _loan_eligibility(annual_ctc)
        self.eligible = self.loan_eligible >= _REQUIRED_LOAN
        ctc_needed = _ctc_needed_for_required_loan()
        self.shortfall_pct = (
            max(ctc_needed - annual_ctc, 0) / annual_ctc * 100
            if annual_ctc > 0 else 0
        )
        # % of required JUTAKU loan eligible for (3B1 for Option B message)
        self.eligible_pct = round(self.loan_eligible / _REQUIRED_LOAN * 100, 1)


class LoanAnalysis:
    """
    DM LOAN — primary analysis after user provides annual CTC.
    Uses 7.1% rate for eligibility and EMI.
    """
    def __init__(self, annual_ctc: float):
        self.annual_ctc = annual_ctc
        self.loan_eligible = _loan_eligibility(annual_ctc)
        self.required = _REQUIRED_LOAN
        self.eligible = self.loan_eligible >= _REQUIRED_LOAN
        self.shortfall = max(_REQUIRED_LOAN - self.loan_eligible, 0)
        # % of required JUTAKU loan eligible for (3B1 for Option B message)
        self.eligible_pct = round(self.loan_eligible / _REQUIRED_LOAN * 100, 1)


class RentVsEmiAnalysis:
    """
    DM LOAN — follow-up comparison when user provides monthly rent
    after seeing their loan eligibility.
    Uses the LOAN flow EMI (7.1% rate).
    """
    def __init__(self, monthly_rent: float):
        self.monthly_rent = monthly_rent
        self.rent_at_possession = _rent_at_possession(monthly_rent)
        self.emi = _EMI_LOAN
        self.coverage_pct = self.rent_at_possession / self.emi * 100
        self.monthly_gap = max(self.emi - self.rent_at_possession, 0)
        self.breakeven_yr = (
            _breakeven_year(monthly_rent, "LOAN")
            if self.coverage_pct < 100
            else None
        )


class ShareAnalysis:
    """
    DM SHARE — combined household rent at possession vs JUTAKU EMI.
    rent_per_person × sharers gives the household total; hike cycles
    applied to the combined figure. Benchmark is the RENT-flow EMI.
    """
    def __init__(self, rent_per_person: float, sharers: float):
        self.rent_per_person = rent_per_person
        self.sharers = sharers
        combined_now = rent_per_person * sharers
        self.combined_at_possession = _rent_at_possession(combined_now)
        self.emi = _EMI_RENT
        self.coverage_pct = self.combined_at_possession / self.emi * 100
        self.per_person_emi = self.emi / sharers
