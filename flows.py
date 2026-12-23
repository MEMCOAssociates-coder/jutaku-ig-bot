"""
State machines for the three JUTAKU DM flows.

  DM RENT  : ask monthly rent → rent-at-possession vs EMI → optional CTC
             eligibility follow-up → site visit booking → end
  DM SHARE : ask monthly rent per person + sharers → combined rent vs EMI
             → per-person share → end
  DM LOAN  : ask annual CTC → loan eligibility vs required loan → optional
             rent-vs-EMI follow-up or site visit booking → end

Rent and Share have a "no response → assume default" timeout fallback.
Loan has no fallback — it waits indefinitely (matches source flowchart).
Optional follow-up states are silently cleaned up after an extended timeout.
"""

import re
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

# Regex to extract DD/MM/YY and HH:MM from a date-time reply
_DT_RE = re.compile(r'(\d{1,2}/\d{1,2}/\d{2,4})\s+(\d{1,2}:\d{2})')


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

# ── Shared site-visit messages ────────────────────────────────────────────────

_SITE_VISIT_PROMPT = "🤖 To discuss down payment DM Site visit."

_DATETIME_ASK = (
    "🤖 Please Let us know your date and time you would like to visit with JUTAKU "
    "in Following format date DD/MM/YY And time HH:MM (24 Hours format)."
)

_BROCHURE_OFFER = (
    "🤖 We will be more than happy to get your contact as that would make it easier "
    "for our sales team to send across our Brochure and other Details of the project"
)

_CONTACT_THANKS = (
    "🤖 Thank you for sharing your contact number!\n\n"
    "Our sales team will reach out to you shortly to assist you with JUTAKU "
    "and share the project details.\n\n"
    "We look forward to connecting with you!"
)


def _booking_confirmation(date_str: str, time_str: str) -> str:
    return (
        f"🤖 Thank you for your Confirmation and your site visit has been booked for "
        f"{date_str} At {time_str}. Looking Forward to see you soon and our sales team "
        f"will more than happy to assist you. You can reach our sales team members "
        f"anytime from morning 10AM TO 6PM On the following numbers.\n+91-9187224980"
    )


_SITE_VISIT_RE = re.compile(r"\bsite\s*visit\b", re.IGNORECASE)

def _is_site_visit(text: str) -> bool:
    return bool(_SITE_VISIT_RE.search(text))


def _handle_site_visit_states(session: Session, text: str, send: SendFn) -> bool:
    """Handle awaiting_site_visit and awaiting_datetime states. Returns True if handled."""
    if session.state == "awaiting_site_visit":
        if _is_site_visit(text):
            send(session.sender_id, _DATETIME_ASK)
            session.state = "awaiting_datetime"
            session.touch()
        else:
            send(session.sender_id, _SITE_VISIT_PROMPT)
        return True

    if session.state == "awaiting_datetime":
        m = _DT_RE.search(text)
        if m:
            date_str, time_str = m.group(1), m.group(2)
            send(session.sender_id, _booking_confirmation(date_str, time_str))
            send(session.sender_id, _BROCHURE_OFFER)
            session.state = "awaiting_contact"
            session.touch()
        else:
            send(session.sender_id, _DATETIME_ASK)
            session.touch()
        return True

    if session.state == "awaiting_contact":
        send(session.sender_id, _CONTACT_THANKS)
        end_session(session.sender_id, session.account_id)
        return True

    return False


def disclose_once(session: Session, send: SendFn):
    if not session.disclosed:
        send(session.sender_id, BOT_DISCLOSURE)
        session.disclosed = True


# ====================================================================
# DM RENT FLOW
# ====================================================================

_RENT_INITIAL = (
    "🤖 You're chatting with the JUTAKU automated assistant, type your exact rent in "
    "5-digit Numeric value to know how much part of your own house (JUTAKU) will be "
    "covered by your existing wasted rent.\nExample: 25000"
)

_RENT_TIMEOUT_NOTE = (
    "No worries — I'll use a typical Bengaluru rent of ₹30,000 for your estimate:"
)


def _rent_main_messages(session: Session, monthly_rent: float, send: SendFn):
    r = RentAnalysis(monthly_rent)

    send(
        session.sender_id,
        f"🤖 Do you know your existing wasted rent which you would be giving to your "
        f"landlord by Handover of JUTAKU (May 2029) would be "
        f"Rs.{r.rent_till_possession:,.0f}",
    )

    send(
        session.sender_id,
        f"Congratulations your existing wasted rent will be "
        f"Rs.{r.rent_at_possession:,.0f} by handover of JUTAKU and will cover your "
        f"{r.coverage_pct:.1f}% of your EMI on first year of JUTAKU Handover "
        f"Which will cover {r.loan_coverage_pct:.1f}% of your loan amount which is "
        f"{r.home_ownership_pct:.1f}% of your home ownership in JUTAKU. "
        f"Considering Bangalore standard rental increase of 10% and 7.6% Home loan "
        f"interest rate.",
    )

    send(session.sender_id, "🤖 To know your loan eligibility DM CTC.")

    session.data["monthly_rent"] = monthly_rent
    session.state = "awaiting_ctc_followup"
    session.touch()


def _rent_ctc_reply(session: Session, annual_ctc: float, send: SendFn):
    chk = CtcEligibilityCheck(annual_ctc)
    if chk.eligible:
        send(
            session.sender_id,
            "🤖 Congratulations you are eligible for loan with your current CTC "
            "(Based on your CIBIL score, final approval is subject to bank assessment.)",
        )
    else:
        send(
            session.sender_id,
            f"🤖 Congratulations You are eligible for {chk.eligible_pct:.1f}% "
            f"of Loan on JUTAKU Property value.",
        )

    send(session.sender_id, _SITE_VISIT_PROMPT)
    session.state = "awaiting_site_visit"
    session.touch()


def handle_rent_reply(session: Session, text: str, numbers: list, send: SendFn):
    session.touch()

    if session.state == "awaiting_first_reply":
        session.state = "awaiting_rent_amount"
        send(session.sender_id, _RENT_INITIAL)
        return

    if session.state == "awaiting_rent_amount":
        if numbers:
            _rent_main_messages(session, numbers[0], send)
        else:
            send(session.sender_id, "What's the number? e.g. 25000")
        return

    if session.state == "awaiting_ctc_followup":
        if _is_site_visit(text):
            send(session.sender_id, _SITE_VISIT_PROMPT)
            session.state = "awaiting_site_visit"
            session.touch()
            return
        if numbers:
            _rent_ctc_reply(session, numbers[0], send)
        else:
            send(
                session.sender_id,
                "Reply with your annual CTC to check eligibility (e.g. 1200000), "
                "or reply 'Site Visit' to book a property visit.",
            )
        return

    if _handle_site_visit_states(session, text, send):
        return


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

    if r.eligible:
        send(
            session.sender_id,
            "🤖 Congratulations you are eligible for loan with your current CTC "
            "(Based on your CIBIL score, final approval is subject to bank assessment.)",
        )
    else:
        send(
            session.sender_id,
            f"🤖 Congratulations You are eligible for {r.eligible_pct:.1f}% "
            f"of Loan on JUTAKU Property value.",
        )

    send(session.sender_id, _SITE_VISIT_PROMPT)

    send(
        session.sender_id,
        "📊 Curious how your current rent compares to the JUTAKU EMI? "
        "Reply with your monthly rent.",
    )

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
            send(session.sender_id, _DATETIME_ASK)
            session.state = "awaiting_datetime"
            session.touch()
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
            session.state = "awaiting_site_visit"
            session.touch()
        else:
            send(
                session.sender_id,
                "Reply with your monthly rent to compare (e.g. 25000), "
                "or reply 'Site Visit' to book a property visit.",
            )
        return

    if _handle_site_visit_states(session, text, send):
        return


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
_FOLLOWUP_STATES = {
    "awaiting_ctc_followup",
    "awaiting_rent_followup",
    "awaiting_site_visit",
    "awaiting_datetime",
    "awaiting_contact",
}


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
