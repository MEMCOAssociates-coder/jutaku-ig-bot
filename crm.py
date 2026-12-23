"""
JUTAKU CRM integration.

Sends contacts to the CRM as either a site-visit booking or a plain lead,
depending on whether a visit date/time was collected from the customer.
"""

import logging
import os
import re
from datetime import date, datetime

import requests

log = logging.getLogger(__name__)

# Switch to live URL in prod: https://crm.memcoskyline.com
CRM_BASE = os.getenv("CRM_BASE_URL", "http://187.77.184.154:3100").rstrip("/")

# Slot availability is counted from this base date (day_index 1 = 2026-06-01)
_SLOT_BASE = date(2026, 6, 1)

_TIMEOUT = 10  # seconds


def extract_phone(text: str) -> str | None:
    """Return the last 10 digits found in text, or None if fewer than 10 digits."""
    digits = re.sub(r"\D", "", text)
    if len(digits) >= 10:
        return digits[-10:]
    return None


def _parse_visit_date(date_str: str) -> date | None:
    """Parse DD/MM/YY or DD/MM/YYYY from the bot's captured date string."""
    for fmt in ("%d/%m/%y", "%d/%m/%Y"):
        try:
            return datetime.strptime(date_str, fmt).date()
        except ValueError:
            continue
    return None


def _day_index(visit_date: date) -> int:
    return (visit_date - _SLOT_BASE).days + 1


def register_lead(phone: str, flow: str, sender_id: str = "") -> dict:
    """POST /api/leads/website — register a plain lead."""
    payload = {
        "name": "Instagram DM",
        "phone": phone,
        "formType": "contact_us",
        "site": "jutaku.life",
        "utmSource": "instagram",
        "utmMedium": "organic",
        "utmCampaign": f"DM {flow.upper()}",
        "visitorId": sender_id or phone,
    }
    try:
        resp = requests.post(
            f"{CRM_BASE}/api/leads/website",
            json=payload,
            timeout=_TIMEOUT,
        )
        data = resp.json()
        if resp.status_code == 409:
            log.info("CRM: lead already exists for phone %s", phone)
        elif not data.get("success"):
            log.warning("CRM lead failed: %s", data)
        return data
    except Exception as exc:
        log.error("CRM register_lead error: %s", exc)
        return {"success": False, "error": str(exc)}


def book_site_visit(
    phone: str,
    date_str: str,
    time_str: str,
    flow: str,
    sender_id: str = "",
) -> dict:
    """POST /api/public/book-slot — book a site visit."""
    visit_date = _parse_visit_date(date_str)
    if visit_date is None:
        log.error("CRM book_site_visit: cannot parse date %r", date_str)
        return {"ok": False, "reason": "invalid_date"}

    payload = {
        "name": "Instagram DM",
        "phone": phone,
        "day_index": _day_index(visit_date),
        "slot_start": time_str,
        "guests": 1,
        "utm_source": "instagram",
        "utm_medium": "organic",
        "utm_campaign": f"DM {flow.upper()}",
        "page_url": "https://jutaku.life",
        "referrer": "https://instagram.com",
    }
    try:
        resp = requests.post(
            f"{CRM_BASE}/api/public/book-slot",
            json=payload,
            timeout=_TIMEOUT,
        )
        data = resp.json()
        if not data.get("ok"):
            log.warning("CRM book-slot failed: %s", data)
        return data
    except Exception as exc:
        log.error("CRM book_site_visit error: %s", exc)
        return {"ok": False, "reason": str(exc)}
