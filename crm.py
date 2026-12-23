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


def _time_to_mins(t: str) -> int:
    h, m = map(int, t.split(":"))
    return h * 60 + m


def _label_to_slot_start(label: str) -> str | None:
    """Parse CRM label '10:00 AM - 11:00 AM' or '2:00 PM - 3:00 PM' → '10:00' / '14:00'."""
    part = label.split(" - ")[0].strip()
    for fmt in ("%I:%M %p", "%H:%M"):
        try:
            return datetime.strptime(part, fmt).strftime("%H:%M")
        except ValueError:
            continue
    return None


def _available_slots(visit_date: date) -> list[str]:
    """Return available slot start times (HH:MM 24h) for visit_date, or [] on error."""
    date_iso = visit_date.strftime("%Y-%m-%d")
    try:
        resp = requests.get(
            f"{CRM_BASE}/api/public/visit-slots",
            params={"from": date_iso, "to": date_iso},
            timeout=_TIMEOUT,
        )
        data = resp.json()
        slots = []
        for day in data.get("days", []):
            if day.get("date") != date_iso:
                continue
            for s in day.get("slots", []):
                if s.get("available", 0) <= 0:
                    continue
                t = _label_to_slot_start(s.get("label", ""))
                if t:
                    slots.append(t)
        if not slots:
            log.warning("CRM: no available slots for %s", date_iso)
        return slots
    except Exception as exc:
        log.error("CRM _available_slots error: %s", exc)
        return []


def _nearest_slot(requested: str, slots: list[str]) -> str:
    """Return the available slot closest in time to the requested HH:MM."""
    if requested in slots:
        return requested
    req_mins = _time_to_mins(requested)
    return min(slots, key=lambda s: abs(_time_to_mins(s) - req_mins))


def register_lead(phone: str, flow: str, sender_id: str = "",
                  visit_note: str = "", name: str = "Instagram DM") -> dict:
    """POST /api/leads/website — register a plain lead."""
    campaign = f"DM {flow.upper()}"
    if visit_note:
        campaign += f" | Visit: {visit_note}"
    payload = {
        "name": name,
        "phone": phone,
        "formType": "contact_us",
        "site": "jutaku.life",
        "utmSource": "instagram",
        "utmMedium": "organic",
        "utmCampaign": campaign,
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
        else:
            log.info("CRM: lead registered for phone %s", phone)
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
    name: str = "Instagram DM",
) -> dict:
    """POST /api/public/book-slot with the nearest available slot.
    Falls back to register_lead if no slots are available for that date.
    """
    visit_date = _parse_visit_date(date_str)
    if visit_date is None:
        log.error("CRM book_site_visit: cannot parse date %r", date_str)
        return register_lead(phone, flow, sender_id,
                             visit_note=f"{date_str} {time_str}")

    # Find the nearest available slot to what the customer requested
    slots = _available_slots(visit_date)
    if not slots:
        log.warning("CRM: no slots for %s — registering as lead", date_str)
        return register_lead(phone, flow, sender_id,
                             visit_note=f"{date_str} {time_str}", name=name)

    slot = _nearest_slot(time_str, slots)
    if slot != time_str:
        log.info("CRM: requested %s not available, using nearest slot %s", time_str, slot)

    payload = {
        "name": name,
        "phone": phone,
        "day_index": _day_index(visit_date),
        "slot_start": slot,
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
        if data.get("ok"):
            booking_id = (data.get("id") or data.get("_id")
                          or data.get("booking_id") or data.get("visitId"))
            log.info("CRM: site visit booked for phone %s slot %s id=%s",
                     phone, slot, booking_id)
            data["_booking_id"] = booking_id  # normalised key for caller
        else:
            log.warning("CRM book-slot failed: %s — registering as lead", data)
            return register_lead(phone, flow, sender_id,
                                 visit_note=f"{date_str} {time_str}", name=name)
        return data
    except Exception as exc:
        log.error("CRM book_site_visit error: %s", exc)
        return register_lead(phone, flow, sender_id,
                             visit_note=f"{date_str} {time_str}", name=name)


def update_booking_phone(booking_id: str, real_phone: str,
                         flow: str, sender_id: str = "") -> dict:
    """PATCH the existing booking to replace the placeholder phone with the real one.
    Falls back to register_lead if the CRM has no PATCH endpoint.
    """
    try:
        resp = requests.patch(
            f"{CRM_BASE}/api/public/book-slot/{booking_id}",
            json={"phone": real_phone, "name": "Instagram DM"},
            timeout=_TIMEOUT,
        )
        if resp.status_code in (200, 204):
            try:
                data = resp.json()
            except Exception:
                data = {"ok": True}
            log.info("CRM: booking %s updated with real phone %s", booking_id, real_phone)
            return data
        # PATCH not supported — fall through to lead registration
        log.warning("CRM PATCH booking returned %s, registering as lead instead",
                    resp.status_code)
    except Exception as exc:
        log.error("CRM update_booking_phone error: %s", exc)

    return register_lead(real_phone, flow, sender_id)
