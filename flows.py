"""
State machines for the three JUTAKU DM flows.

  DM RENT  : ask monthly rent → rent-at-possession vs EMI → optional CTC
             eligibility follow-up → end
  DM SHARE : ask monthly rent per person + sharers → combined rent vs EMI
             → per-person share → end
  DM LOAN  : ask annual CTC → loan eligibility vs required loan → optional
             rent-vs-EMI follow-up → end

Rent and Share have a "no response → assume default" timeout fallback.
Loan has no fallback — it waits indefinitely (matches source flowchart).
Optional follow-up states (awaiting_ctc_followup, awaiting_rent_followup)
are silently cleaned up after an extended timeout.
"""

import time
from dataclasses import dataclass, field
from typing import Callable, Optional

from calculator import (
    RentAnalysis,
    CtcEligibilityCheck,
    LoanAnalysis,
    RentVsEmiAnalysis,
    ShareAnalysis,
)

DEFAULT_WAIT_MINUTES = 60
DEFAULT_RENT         = 30_000
DEFAULT_SHARERS      = 2


# ── Session ───────────────────────────────────────────────────────────────────

@dataclass
class Session:
    sender_id:   str
    flow:        str           # "rent" | "share" | "loan"
    state:       str
    account_id:  str = ""
    data:        dict = field(default_factory=dict)
    last_update: float = field(default_factory=time.time)
    disclosed:   bool = False

    def touch(self):
        self.last_update = time.time()


SESSIONS: dict[tuple, Session] = {}


def get_session(sender_id: str, account_id: str = "") -> Optional[Session]:
    return SESSIONS.get((account_id, sender_id))


def start_session(sender_id: str, flow: str, account_id: str = "") -> Session:
    s = Session(sender_id=sender_id, flow=flow, state="awaiting_first_reply",
                account_id=account_id)
    SESSIONS[(account_id, sender_id)] = s
    return s


def end_session(sender_id: str, account_id: str = ""):
    SESSIONS.pop((account_id, sender_id), None)


# ── Messaging helpers ─────────────────────────────────────────────────────────

SendFn = Callable[[str, str], None]

BOT_DISCLOSURE = (
    "🤖 You're chatting with the JUTAKU automated assistant, not a person."
)

_SITE_VISIT_MSG = (
    "📍 Book your exclusive visit to the JUTAKU Experience Centre, "
    "Singhasandra, Bengaluru — reply 'Site Visit' or reach our team directly."
)


def disclose_once(session: Session, send: SendFn):
    if not session.disclosed:
        send(session.sender_id, BOT_DISCLOSURE)
        session.disclosed = True


def _is_site_visit(text: str) -> bool:
    t = text.lower()
    return "site" in t or "visit" in t


# ====================================================================
# DM RENT FLOW
# ====================================================================

_RENT_ASK = "What's your current monthly rent? (e.g. 25000)"

_RENT_TIMEOUT_NOTE = (
    "No worries — I'll use a typical Bengaluru rent of ₹30,000 for your estimate:"
)


def _rent_main_messages(session: Session, monthly_rent: float, send: SendFn):
    r = RentAnalysis(monthly_rent)

    send(
        session.sender_id,
        f"📈 By possession in May 2029, your monthly rent is projected to be "
        f"₹{r.rent_at_possession:,.0f}.\n\n"
        f"JUTAKU's starting EMI is ₹{r.emi:,.0f}/month — your rent will already "
        f"cover {r.coverage_pct:.0f}% of that from Day 1.",
    )

    if r.breakeven_yr is not None:
        send(
            session.sender_id,
            f"📅 Based on typical Bengaluru rent growth, your rent will surpass "
            f"the EMI by Year {r.breakeven_yr} of ownership. After that, you're "
            "effectively paying less than you would have paid in rent.",
        )

    send(
        session.sender_id,
        "💡 To check your home loan eligibility, reply with your annual CTC "
        "(e.g. 1200000 for ₹12 lakhs/year).",
    )

    send(session.sender_id, _SITE_VISIT_MSG)

    session.data["monthly_rent"] = monthly_rent
    session.state = "awaiting_ctc_followup"
    session.touch()


def handle_rent_reply(session: Session, text: str, numbers: list, send: SendFn):
    session.touch()

    if session.state == "awaiting_first_reply":
        session.state = "awaiting_rent_amount"
        send(session.sender_id, _RENT_ASK)
        return

    if session.state == "awaiting_rent_amount":
        if numbers:
            _rent_main_messages(session, numbers[0], send)
        else:
            send(session.sender_id, "What's the number? e.g. 25000")
        return

    if session.state == "awaiting_ctc_followup":
        if _is_site_visit(text):
            send(session.sender_id, _SITE_VISIT_MSG)
            end_session(session.sender_id, session.account_id)
            return
        if numbers:
            annual_ctc = numbers[0]
            chk = CtcEligibilityCheck(annual_ctc)
            if chk.eligible:
                send(
                    session.sender_id,
                    "✅ Based on your annual CTC, you are eligible for the full "
                    "JUTAKU home loan. Your next step is a site visit — "
                    + _SITE_VISIT_MSG,
                )
            else:
                send(
                    session.sender_id,
                    f"Your CTC is about {chk.shortfall_pct:.0f}% short of the "
                    "required threshold. If you have a co-applicant or additional "
                    "income, the door is still open — " + _SITE_VISIT_MSG,
                )
            end_session(session.sender_id, session.account_id)
        else:
            send(
                session.sender_id,
                "Reply with your annual CTC to check eligibility (e.g. 1200000), "
                "or reply 'Site Visit' to book a property visit.",
            )


def rent_timeout_fallback(session: Session, send: SendFn):
    send(session.sender_id, _RENT_TIMEOUT_NOTE)
    _rent_main_messages(session, DEFAULT_RENT, send)


# ====================================================================
# DM SHARE FLOW
# ====================================================================

_SHARE_ASK = (
    "How many people are sharing (Y), and what's each person's monthly "
    "rent (X)? Send both numbers — e.g. \"25000, 2\"."
)

_SHARE_TIMEOUT_NOTE = (
    "No worries — I'll use a typical shared setup (₹30,000 rent, 2 sharers) "
    "for your estimate:"
)


def _share_outcome_msg(r: ShareAnalysis) -> str:
    pct = r.coverage_pct
    if pct > 100.1:
        return (
            '💰 "Save the Difference. Own It Together."\n'
            f"Your combined household rent exceeds the JUTAKU EMI — the monthly "
            f"surplus can go straight to savings, split {r.sharers:g} ways."
        )
    if pct >= 99.9:
        return (
            '🏠 "No Extra Burden. Just Ownership."\n'
            "Your combined rent matches the JUTAKU EMI — no extra spend, just "
            "an asset instead of rent receipts, shared by all."
        )
    return (
        '🏡 "Pay a Little Extra. Own It Together."\n'
        f"Chip in just the difference between your combined rent and the EMI — "
        f"split {r.sharers:g} ways, it's manageable."
    )


def _finish_share(session: Session, rent_per_person: float, sharers: float,
                  send: SendFn):
    r = ShareAnalysis(rent_per_person, sharers)

    send(
        session.sender_id,
        f"📈 By possession in May 2029, your combined household rent is projected "
        f"to reach ₹{r.combined_at_possession:,.0f}/month.\n\n"
        f"JUTAKU's starting EMI is ₹{r.emi:,.0f}/month — your combined rent "
        f"covers {r.coverage_pct:.0f}% of that from Day 1.",
    )

    send(session.sender_id, _share_outcome_msg(r))

    send(
        session.sender_id,
        f"👤 Each person's share of the JUTAKU EMI: "
        f"₹{r.per_person_emi:,.0f}/month.",
    )

    end_session(session.sender_id, session.account_id)


def handle_share_reply(session: Session, text: str, numbers: list, send: SendFn):
    session.touch()

    if session.state == "awaiting_first_reply":
        session.state = "awaiting_xy"
        send(session.sender_id, _SHARE_ASK)
        return

    if session.state == "awaiting_xy":
        pending = session.data.setdefault("numbers", [])
        pending.extend(numbers)
        if len(pending) >= 2:
            x, y = pending[0], pending[1]
            _finish_share(session, x, y, send)
        elif len(pending) == 1:
            send(session.sender_id, "Got it. And how many people are sharing?")
        else:
            send(session.sender_id, _SHARE_ASK)


def share_timeout_fallback(session: Session, send: SendFn):
    send(session.sender_id, _SHARE_TIMEOUT_NOTE)
    _finish_share(session, DEFAULT_RENT, DEFAULT_SHARERS, send)


# ====================================================================
# DM LOAN FLOW
# ====================================================================

_LOAN_ASK = (
    "To calculate your home loan eligibility, share your annual CTC 💼\n"
    "(e.g. 1200000 for ₹12 lakhs/year)"
)


def _loan_main_messages(session: Session, annual_ctc: float, send: SendFn):
    r = LoanAnalysis(annual_ctc)

    send(
        session.sender_id,
        f"🏦 Based on your annual CTC, your indicative home loan eligibility "
        f"is ₹{r.loan_eligible:,.0f}.\n\n"
        f"The JUTAKU unit requires a loan of ₹{r.required:,.0f}.",
    )

    if r.eligible:
        send(
            session.sender_id,
            "✅ Your eligibility meets the required amount. Final approval is "
            "subject to the bank's assessment — but you're on track!",
        )
    else:
        send(
            session.sender_id,
            f"⚠️ Your eligibility is ₹{r.shortfall:,.0f} short of the required "
            "amount. A co-applicant or a higher down payment may bridge the gap.",
        )

    send(
        session.sender_id,
        "📊 Curious how your current rent compares to the JUTAKU EMI? "
        "Reply with your monthly rent.",
    )

    send(session.sender_id, _SITE_VISIT_MSG)

    session.data["annual_ctc"] = annual_ctc
    session.state = "awaiting_rent_followup"
    session.touch()


def handle_loan_reply(session: Session, text: str, numbers: list, send: SendFn):
    session.touch()

    if session.state == "awaiting_first_reply":
        session.state = "awaiting_ctc"
        send(session.sender_id, _LOAN_ASK)
        return

    if session.state == "awaiting_ctc":
        if numbers:
            _loan_main_messages(session, numbers[0], send)
        else:
            send(session.sender_id, "What's the number? e.g. 1200000 for ₹12 lakhs/year")
        return

    if session.state == "awaiting_rent_followup":
        if _is_site_visit(text):
            send(session.sender_id, _SITE_VISIT_MSG)
            end_session(session.sender_id, session.account_id)
            return
        if numbers:
            monthly_rent = numbers[0]
            rv = RentVsEmiAnalysis(monthly_rent)

            msg = (
                f"📈 By possession, your monthly rent will cover "
                f"{rv.coverage_pct:.0f}% of the JUTAKU EMI.\n\n"
            )
            if rv.breakeven_yr is not None:
                msg += (
                    f"The monthly gap is ₹{rv.monthly_gap:,.0f} — this narrows "
                    "each year as your rent grows. Based on typical Bengaluru "
                    f"trends, your rent will overtake the EMI by "
                    f"Year {rv.breakeven_yr} of ownership."
                )
            else:
                msg += (
                    "Your rent will already exceed the EMI from Day 1 — "
                    "ownership costs you less than renting would."
                )
            send(session.sender_id, msg)
            end_session(session.sender_id, session.account_id)
        else:
            send(
                session.sender_id,
                "Reply with your monthly rent to compare (e.g. 25000), "
                "or reply 'Site Visit' to book a property visit.",
            )


def loan_timeout_fallback(session: Session, send: SendFn):
    # Loan has no fallback — the session just keeps waiting (per source diagram).
    pass


# ── Dispatch tables ───────────────────────────────────────────────────────────

HANDLERS: dict[str, Callable] = {
    "rent":  handle_rent_reply,
    "share": handle_share_reply,
    "loan":  handle_loan_reply,
}

TIMEOUT_HANDLERS: dict[str, Callable] = {
    "rent":  rent_timeout_fallback,
    "share": share_timeout_fallback,
    "loan":  loan_timeout_fallback,
}

# States where the bot is mid-qualification and needs the fallback to fire.
_ACTIVE_WAIT_STATES = {
    "rent":  {"awaiting_first_reply", "awaiting_rent_amount"},
    "share": {"awaiting_first_reply", "awaiting_xy"},
}

# Optional follow-up states — cleaned up silently after an extended timeout.
_FOLLOWUP_STATES = {"awaiting_ctc_followup", "awaiting_rent_followup"}


def check_timeouts(send_for: Callable[[str], SendFn],
                   wait_minutes: float = DEFAULT_WAIT_MINUTES):
    cutoff         = time.time() - wait_minutes * 60
    cutoff_followup = time.time() - wait_minutes * 60 * 24   # 24× for follow-ups

    for session in list(SESSIONS.values()):
        if (session.flow in _ACTIVE_WAIT_STATES
                and session.state in _ACTIVE_WAIT_STATES[session.flow]
                and session.last_update < cutoff):
            TIMEOUT_HANDLERS[session.flow](session, send_for(session.account_id))

        elif (session.state in _FOLLOWUP_STATES
              and session.last_update < cutoff_followup):
            end_session(session.sender_id, session.account_id)
