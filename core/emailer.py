"""The Email Agent.

Approval-first outreach for SalesTC Intl Logistics:

* Builds personalized first-touch and follow-up drafts from each lead
* Holds every email in a review queue; nothing sends without approval
* Sends only approved drafts, within a daily cap, re-checking suppression
* Adds a compliance footer and an unsubscribe route
* Reads IMAP replies and moves leads to "replied"

No purchased lists, no bulk blasts, no sending while sending is paused.
"""

from __future__ import annotations

import imaplib
import json
import os
import poplib
import re
import secrets
import smtplib
import sqlite3
import ssl
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta, timezone
from email import message_from_bytes
from email.header import decode_header, make_header
from email.message import EmailMessage
from email.utils import formatdate, make_msgid, parseaddr, parsedate_to_datetime

from core.activity import log_activity, now_iso
from core.config import BUSINESS, CAMPAIGN, DAILY_TARGETS
from core.db import get_setting, set_setting
from core.leads import add_suppression, is_suppressed

USER_AGENT = "SalesTC-EmailAgent/1.0 (+https://salestcintllogistics.netlify.app)"
MAX_SUBJECT = 200
MAX_BODY = 12000
FOLLOWUP_DAYS = 3
MAX_SEQUENCE_STEP = 3

SENDABLE_STATUSES = {"new", "contacted"}
BLOCKED_EMAIL_STATUSES = {"invalid", "risky", "suppressed", "missing"}
RESERVED_DOMAINS = (
    ".example", ".test", ".invalid", ".localhost",
    ".example.com", ".example.net", ".example.org",
)
RESERVED_NAMES = {"example", "test", "invalid", "localhost"}


def _is_reserved_domain(email: str) -> bool:
    """True for documentation/test addresses that must never go to the internet."""
    domain = (email or "").rsplit("@", 1)[-1].strip().lower().strip(".")
    return (
        domain in RESERVED_NAMES
        or domain.endswith(RESERVED_DOMAINS)
        or domain in {"example.com", "example.net", "example.org"}
    )

TRADE_LABELS = {
    "importer": "Importer",
    "exporter": "Exporter",
    "both": "Importer & exporter",
    "shipper": "Shipper",
    "forwarder": "Freight forwarder",
    "carrier": "Carrier",
    "other": "Other",
}

SEGMENT_PLURALS = {
    "importer": "importers",
    "exporter": "exporters",
    "both": "trading companies",
    "shipper": "shippers",
    "forwarder": "freight forwarders",
    "carrier": "carriers",
    "other": "businesses",
}

ORIGIN_LABELS = [
    ("united states", "the USA"),
    ("usa", "the USA"),
    ("u.s.a", "the USA"),
    ("canada", "Canada"),
    ("united kingdom", "the UK"),
    ("uk", "the UK"),
    ("england", "the UK"),
    ("germany", "Germany"),
    ("europe", "Europe"),
    ("dubai", "Dubai"),
    ("uae", "Dubai"),
    ("china", "China"),
    ("turkey", "Turkey"),
    ("india", "India"),
    ("asia", "Asia"),
]

CARGO_RULES = [
    (
        r"\b(cars?|vehicles?|suvs?|buses?|trucks?|automotive|auto parts|fleet|dealership)\b",
        "vehicles",
        "vehicles",
    ),
    (
        r"\b(machinery|machines?|excavators?|equipment|generators?|spare parts|industrial)\b",
        "machinery and spare parts",
        "machinery",
    ),
    (
        r"\b(project cargo|oversized|heavy lift|construction|mining)\b",
        "project cargo",
        "project cargo",
    ),
    (
        r"\b(medical|pharma|hospital|clinical|health)\b",
        "medical supplies",
        "medical supplies",
    ),
    (
        r"\b(building materials|tiles|cement|steel|roofing)\b",
        "building materials",
        "building materials",
    ),
    (
        r"\b(agro|agricultural|farm|food|commodit\w*)\b",
        "agricultural goods",
        "agro cargo",
    ),
    (
        r"\b(textiles?|garments?|apparel|fabric)\b",
        "textiles",
        "textiles",
    ),
]

SPAM_WORDS = {
    "free", "guarantee", "guaranteed", "urgent", "act now", "risk-free",
    "100%", "cheapest", "best price", "limited time", "no cost", "winner",
}


class EmailConfigError(RuntimeError):
    """Raised when sending needs credentials that are not configured."""


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------


def _env(key: str, default: str = "") -> str:
    return (os.environ.get(key) or default).strip()


def smtp_config() -> dict:
    host = _env("SMTP_HOST")
    port = int(_env("SMTP_PORT", "587") or 587)
    security = _env("SMTP_SECURITY", "starttls").lower()
    if security not in {"starttls", "ssl", "none"}:
        security = "starttls"
    user = _env("SMTP_USER")
    password = _env("SMTP_PASSWORD")
    from_email = _env("SMTP_FROM", user)
    from_name = _env("SMTP_FROM_NAME", BUSINESS["name"])
    mailing_address = _env("MAILING_ADDRESS")
    public_base_url = _env("PUBLIC_BASE_URL").rstrip("/")

    missing: list[str] = []
    if not host:
        missing.append("SMTP_HOST")
    if not user:
        missing.append("SMTP_USER")
    local_relay = security == "none" and host in {"127.0.0.1", "localhost"}
    if not password and not local_relay:
        missing.append("SMTP_PASSWORD")
    if not from_email and user:
        missing.append("SMTP_FROM")
    if not mailing_address:
        missing.append("MAILING_ADDRESS")
    if not public_base_url:
        missing.append("PUBLIC_BASE_URL")

    return {
        "host": host,
        "port": port,
        "security": security,
        "user": user,
        "password": password,
        "from_email": from_email,
        "from_name": from_name,
        "mailing_address": mailing_address,
        "public_base_url": public_base_url,
        "configured": not missing,
        "missing": missing,
    }


def imap_config() -> dict:
    host = _env("IMAP_HOST")
    port = int(_env("IMAP_PORT", "993") or 993)
    security = _env("IMAP_SECURITY", "ssl").lower()
    user = _env("IMAP_USER", _env("SMTP_USER"))
    password = _env("IMAP_PASSWORD", _env("SMTP_PASSWORD"))
    mailbox = _env("IMAP_MAILBOX", "INBOX")
    missing: list[str] = []
    if not host:
        missing.append("IMAP_HOST")
    if not user:
        missing.append("IMAP_USER")
    if not password:
        missing.append("IMAP_PASSWORD")
    return {
        "host": host,
        "port": port,
        "security": security,
        "user": user,
        "password": password,
        "mailbox": mailbox,
        "configured": not missing,
        "missing": missing,
    }


def pop3_config() -> dict:
    """POP3 is the fallback inbox for providers without IMAP (and Mailpit)."""
    host = _env("POP3_HOST")
    security = _env("POP3_SECURITY", "pop3s").lower()
    if security not in {"pop3", "pop3s"}:
        security = "pop3s"
    port = int(_env("POP3_PORT", "995" if security == "pop3s" else "110") or 0)
    user = _env("POP3_USER", _env("SMTP_USER"))
    password = _env("POP3_PASSWORD", _env("SMTP_PASSWORD"))
    missing: list[str] = []
    if not host:
        missing.append("POP3_HOST")
    if not user:
        missing.append("POP3_USER")
    if not password:
        missing.append("POP3_PASSWORD")
    return {
        "host": host,
        "port": port,
        "security": security,
        "user": user,
        "password": password,
        "configured": not missing,
        "missing": missing,
    }


def inbox_config() -> dict:
    """Prefer IMAP, fall back to POP3, and report which one is in use."""
    imap = imap_config()
    if imap["configured"]:
        return {"mode": "imap", "configured": True, "config": imap, "missing": []}
    pop3 = pop3_config()
    if pop3["configured"]:
        return {"mode": "pop3", "configured": True, "config": pop3, "missing": []}
    missing = ["IMAP_HOST/IMAP_PASSWORD or POP3_HOST/POP3_PASSWORD"]
    return {"mode": None, "configured": False, "config": None, "missing": missing}


# ---------------------------------------------------------------------------
# Personalization
# ---------------------------------------------------------------------------


def _clean(value) -> str:
    return str(value or "").strip()


def _first_name(lead: dict) -> str:
    name = _clean(lead.get("contact_name"))
    if not name:
        return ""
    return name.split()[0].strip(".,")


def _greeting(lead: dict) -> str:
    first = _first_name(lead)
    if first:
        return f"Hi {first},"
    company = _clean(lead.get("company")) or "there"
    return f"Hello {company} team,"


def _detect_cargo(lead: dict) -> tuple[str, str, str]:
    """Return (spoken phrase, subject noun, short label)."""
    text = " ".join(
        _clean(lead.get(key)) for key in ("notes", "company", "trade_type")
    ).lower()
    for pattern, phrase, noun in CARGO_RULES:
        if re.search(pattern, text):
            return phrase, noun, phrase
    return "freight", "freight", "general cargo"


def _detect_origin(lead: dict) -> str:
    text = " ".join(
        _clean(lead.get(key)) for key in ("notes", "country")
    ).lower()
    best = ""
    best_index = len(text) + 1
    for needle, label in ORIGIN_LABELS:
        index = text.find(needle)
        if index != -1 and index < best_index:
            best, best_index = label, index
    return best


def _lane(lead: dict) -> str:
    """Describe the active campaign lane, not just the prospect's own country."""
    target = _clean(CAMPAIGN.get("target_market")) or "West Africa"
    source = _clean(CAMPAIGN.get("source_market")) or "the USA"
    country = _clean(lead.get("country")) or target
    origin = _detect_origin(lead) or source

    if country.lower() == target.lower():
        # Prospect is in the destination market: we ship source -> target.
        origin = source
    elif origin.lower() not in country.lower() and country.lower() not in origin.lower():
        origin = country
    return f"from {origin} to {target}"


def _segment(lead: dict) -> str:
    return SEGMENT_PLURALS.get(_clean(lead.get("trade_type")), "businesses")


def _signature() -> str:
    # Use the mailbox that actually sends, not the public address on the site.
    email = _env("SMTP_FROM") or _env("SMTP_USER") or BUSINESS["email"]
    return (
        f"{BUSINESS['name']}\n"
        f"{BUSINESS['tagline']}\n"
        f"WhatsApp: {BUSINESS['whatsapp']}\n"
        f"{email}"
    )


def _unsubscribe_url(token: str, base_url: str | None = None) -> str:
    base = (_env("PUBLIC_BASE_URL") if base_url is None else base_url).rstrip("/")
    if base:
        return f"{base}/u/{token}"
    return ""


def _footer(lead: dict, token: str, base_url: str | None = None) -> str:
    address = _env("MAILING_ADDRESS")
    trade = TRADE_LABELS.get(_clean(lead.get("trade_type")), "freight")
    url = _unsubscribe_url(token, base_url)
    lines = [
        "--",
        _signature(),
    ]
    if address:
        lines.append(address)
    opt_out = (
        f"Not relevant? Unsubscribe: {url}"
        if url
        else 'Not relevant? Reply "unsubscribe" and we will remove you.'
    )
    lines.append(
        f"\nYou received this because {_clean(lead.get('company')) or 'your company'} "
        f"works in {trade.lower()}. {opt_out}"
    )
    return "\n".join(lines)


def compliance_footer(lead: dict, token: str, base_url: str | None = None) -> str:
    """Public helper so seed data and tools reuse the same footer text."""
    return _footer(lead, token, base_url)


def _subject_for(lead: dict, step: int) -> str:
    cargo_phrase, cargo_noun, _label = _detect_cargo(lead)
    target = _clean(CAMPAIGN.get("target_market")) or "West Africa"
    company = _clean(lead.get("company"))
    trade = _clean(lead.get("trade_type"))

    if step == 2:
        return f"Following up — {cargo_noun} freight to {target}"
    if step == 3:
        return f"Should I close the file on {cargo_noun}, {target}?"
    if trade == "forwarder":
        return f"Partnership for {target} deliveries"
    if cargo_noun == "vehicles":
        return f"Door-to-door vehicle shipping to {target}"
    if cargo_noun == "machinery":
        return f"Door-to-door machinery freight to {target}"
    if cargo_noun == "project cargo":
        return f"Project cargo to {target} — door to door"
    if cargo_noun == "medical supplies":
        return f"Medical cargo to {target} — door to door"
    return f"{company} — door-to-door freight to {target}"


def _body_for(lead: dict, step: int, token: str) -> str:
    greeting = _greeting(lead)
    company = _clean(lead.get("company")) or "your company"
    cargo_phrase, cargo_noun, _label = _detect_cargo(lead)
    lane = _lane(lead)
    segment = _segment(lead)
    target = _clean(CAMPAIGN.get("target_market")) or "West Africa"
    footer = _footer(lead, token)

    if step == 2:
        body = (
            f"{greeting}\n\n"
            f"Following up on my note about {cargo_phrase} {lane}. "
            f"We keep hearing the same two things from {segment}: surprise port charges "
            f"and chasing updates.\n\n"
            f"We quote door-to-door up front, send photo updates at loading, transfer and "
            f"delivery, and keep one contact on the file. If a shipment is moving in the "
            f"next few weeks, send me the route and approximate weight or volume — I'll "
            f"price it the same day.\n\n"
            f"Worth a quick call this week?\n\n"
            f"{footer}"
        )
    elif step == 3:
        body = (
            f"{greeting}\n\n"
            f"I don't want to keep landing in your inbox. Should I close the file on "
            f"{cargo_phrase} for now?\n\n"
            f"If freight comes up later, reply with \"quote\" and the route, and I'll pick "
            f"it straight up. Either way, thanks for your time.\n\n"
            f"{footer}"
        )
    elif _clean(lead.get("trade_type")) == "forwarder":
        body = (
            f"{greeting}\n\n"
            f"I came across {company} and wanted to introduce SalesTC Intl Logistics (salesatintlogistics). "
            f"We handle {lane} for forwarders and shippers — pickup, sea or air freight, "
            f"clearance coordination and final-mile delivery, with photo updates at each "
            f"stage.\n\n"
            f"If you ever need an on-the-ground partner for {target} or the wider region, "
            f"send me the lane and cargo details and I'll come back with a door-to-door "
            f"rate within one business day.\n\n"
            f"Open to a quick call this week?\n\n"
            f"{footer}"
        )
    else:
        body = (
            f"{greeting}\n\n"
            f"I came across {company} and the work you do with {cargo_phrase}. "
            f"SalesTC Intl Logistics (salesatintlogistics) handles {lane} — pickup, freight, clearance "
            f"coordination and delivery to the final address, with photo updates at each "
            f"stage.\n\n"
            f"If you have a shipment coming up, reply with the cargo, weight or volume, and "
            f"ready date. I'll send a door-to-door rate and transit time within one business "
            f"day, no obligation.\n\n"
            f"Worth a quick call this week?\n\n"
            f"{footer}"
        )
    return body


# ---------------------------------------------------------------------------
# Draft queue
# ---------------------------------------------------------------------------


def draft_warnings(subject: str, body: str) -> list[str]:
    warnings: list[str] = []
    text = f"{subject}\n{body}".lower()
    if len(body.split()) > 220:
        warnings.append("Long email — trim it before sending.")
    if "{" in body or "}" in body:
        warnings.append("Unfilled placeholder left in the body.")
    for word in sorted(SPAM_WORDS):
        if word in text:
            warnings.append(f'Spam-trigger word: "{word}".')
            break
    if body.count("!") > 2:
        warnings.append("Too many exclamation marks.")
    if subject.isupper() and len(subject) > 8:
        warnings.append("Subject is in capitals.")
    if "unsubscribe" not in body.lower():
        warnings.append("No unsubscribe line in the body.")
    if len(subject) > 90:
        warnings.append("Subject is long — keep it under 90 characters.")
    return warnings


def _open_draft_exists(conn: sqlite3.Connection, lead_id: int) -> bool:
    row = conn.execute(
        "SELECT 1 FROM email_drafts WHERE lead_id = ? "
        "AND status IN ('draft', 'approved', 'sending') LIMIT 1",
        (lead_id,),
    ).fetchone()
    return row is not None


def _next_step(conn: sqlite3.Connection, lead_id: int) -> int | None:
    rows = conn.execute(
        "SELECT sequence_step, sent_at FROM email_drafts "
        "WHERE lead_id = ? AND status = 'sent' ORDER BY sequence_step",
        (lead_id,),
    ).fetchall()
    if not rows:
        return 1
    last_step = max(int(row["sequence_step"]) for row in rows)
    if last_step >= MAX_SEQUENCE_STEP:
        return None
    sent_at = max(_clean(row["sent_at"]) for row in rows)
    try:
        last = datetime.fromisoformat(sent_at)
    except ValueError:
        return None
    if datetime.now() - last < timedelta(days=FOLLOWUP_DAYS):
        return None
    return last_step + 1


def _create_draft(conn: sqlite3.Connection, lead: dict, step: int) -> dict | None:
    token = secrets.token_urlsafe(18)
    subject = _subject_for(lead, step)
    body = _body_for(lead, step, token)
    template = {1: "intro", 2: "follow_up", 3: "close"}[step]
    timestamp = now_iso()
    try:
        cursor = conn.execute(
            """
            INSERT INTO email_drafts
                (lead_id, to_email, subject, body, sequence_step, template, status,
                 scheduled_for, created_at, updated_at, unsubscribe_token)
            VALUES (?, ?, ?, ?, ?, ?, 'draft', ?, ?, ?, ?)
            """,
            (
                lead["id"], lead["email"], subject, body, step, template,
                date.today().isoformat(), timestamp, timestamp, token,
            ),
        )
    except sqlite3.IntegrityError:
        return None
    log_activity(
        conn,
        "email",
        "draft_created",
        f"{lead['company']} — step {step}",
        {"lead_id": lead["id"], "step": step},
    )
    row = conn.execute("SELECT * FROM email_drafts WHERE id = ?", (cursor.lastrowid,)).fetchone()
    return dict(row)


def eligible_leads(conn: sqlite3.Connection) -> list[dict]:
    rows = conn.execute(
        """
        SELECT l.* FROM leads l
        WHERE l.email IS NOT NULL AND l.email <> ''
          AND l.status IN ('new', 'contacted')
          AND l.email_status NOT IN ('invalid', 'risky', 'suppressed', 'missing')
          AND NOT EXISTS (
              SELECT 1 FROM suppression s WHERE s.email = lower(l.email)
          )
          AND NOT EXISTS (
              SELECT 1 FROM email_drafts d
              WHERE d.lead_id = l.id AND d.status IN ('draft', 'approved', 'sending')
          )
        ORDER BY l.score DESC, l.id ASC
        """
    ).fetchall()
    return [dict(row) for row in rows]


def generate_drafts(conn: sqlite3.Connection, limit: int = 20) -> dict:
    limit = max(1, min(int(limit), 50))
    leads = eligible_leads(conn)
    created: list[dict] = []
    skipped = 0
    for lead in leads:
        if len(created) >= limit:
            break
        step = _next_step(conn, lead["id"])
        if step is None:
            skipped += 1
            continue
        draft = _create_draft(conn, lead, step)
        if draft is None:
            skipped += 1
            continue
        created.append(
            {
                "id": draft["id"],
                "company": lead["company"],
                "email": lead["email"],
                "step": step,
            }
        )
    log_activity(
        conn,
        "email",
        "drafts_generated",
        f"{len(created)} draft(s) created, {skipped} lead(s) skipped",
        {"created": len(created), "skipped": skipped},
    )
    return {"created": len(created), "skipped": skipped, "drafts": created}


def list_drafts(conn: sqlite3.Connection, status: str | None = None) -> list[dict]:
    clauses = ["1 = 1"]
    params: list = []
    if status == "closed":
        clauses.append("d.status IN ('failed', 'canceled')")
    elif status:
        clauses.append("d.status = ?")
        params.append(status)
    rows = conn.execute(
        f"""
        SELECT d.*, l.company, l.contact_name, l.role, l.country, l.trade_type,
               l.tier, l.score, l.email_status, l.status AS lead_status
        FROM email_drafts d
        LEFT JOIN leads l ON l.id = d.lead_id
        WHERE {' AND '.join(clauses)}
        ORDER BY
            CASE d.status
                WHEN 'draft' THEN 0
                WHEN 'approved' THEN 1
                WHEN 'failed' THEN 2
                WHEN 'sent' THEN 3
                ELSE 4
            END,
            d.id DESC
        LIMIT 250
        """,
        tuple(params),
    ).fetchall()
    drafts = []
    for row in rows:
        item = dict(row)
        item["warnings"] = draft_warnings(item["subject"], item["body"])
        drafts.append(item)
    return drafts


def draft_counts(conn: sqlite3.Connection) -> dict:
    def scalar(sql: str, params: tuple = ()) -> int:
        row = conn.execute(sql, params).fetchone()
        return int(row[0]) if row else 0

    return {
        "draft": scalar("SELECT COUNT(*) FROM email_drafts WHERE status = 'draft'"),
        "approved": scalar("SELECT COUNT(*) FROM email_drafts WHERE status = 'approved'"),
        "sending": scalar("SELECT COUNT(*) FROM email_drafts WHERE status = 'sending'"),
        "sent": scalar("SELECT COUNT(*) FROM email_drafts WHERE status = 'sent'"),
        "failed": scalar("SELECT COUNT(*) FROM email_drafts WHERE status = 'failed'"),
        "sent_today": scalar(
            "SELECT COUNT(*) FROM email_drafts WHERE status = 'sent' "
            "AND substr(sent_at, 1, 10) = ?",
            (date.today().isoformat(),),
        ),
        "sent_7d": scalar(
            "SELECT COUNT(*) FROM email_drafts WHERE status = 'sent' "
            "AND sent_at >= ?",
            ((date.today() - timedelta(days=7)).isoformat() + "T00:00:00",),
        ),
        "replies": scalar(
            "SELECT COUNT(*) FROM leads WHERE status IN ('replied', 'qualified', 'quoted', 'won')"
        ),
    }


def get_draft(conn: sqlite3.Connection, draft_id: int) -> dict | None:
    row = conn.execute(
        """
        SELECT d.*, l.company, l.contact_name, l.role, l.country, l.trade_type,
               l.tier, l.score, l.email_status, l.status AS lead_status
        FROM email_drafts d
        LEFT JOIN leads l ON l.id = d.lead_id
        WHERE d.id = ?
        """,
        (draft_id,),
    ).fetchone()
    if row is None:
        return None
    item = dict(row)
    item["warnings"] = draft_warnings(item["subject"], item["body"])
    return item


def update_draft(conn: sqlite3.Connection, draft_id: int, fields: dict) -> tuple[dict | None, str]:
    row = conn.execute("SELECT * FROM email_drafts WHERE id = ?", (draft_id,)).fetchone()
    if row is None:
        return None, "Draft not found"
    if row["status"] == "sent":
        return None, "Sent drafts are read-only"
    if row["status"] == "sending":
        return None, "This draft is currently sending"

    updates: dict = {}
    content_changed = False
    if "subject" in fields:
        subject = _clean(fields.get("subject"))
        if not subject:
            return None, "Subject cannot be empty"
        if len(subject) > MAX_SUBJECT:
            return None, f"Subject is too long (max {MAX_SUBJECT})"
        if "\n" in subject or "\r" in subject:
            return None, "Subject cannot contain line breaks"
        if subject != row["subject"]:
            updates["subject"] = subject
            content_changed = True
    if "body" in fields:
        body = str(fields.get("body") or "").strip()
        if len(body) < 20:
            return None, "Body is too short"
        if len(body) > MAX_BODY:
            return None, f"Body is too long (max {MAX_BODY})"
        if body != row["body"]:
            updates["body"] = body
            content_changed = True

    requested_status = _clean(fields.get("status"))
    if requested_status and requested_status not in {"draft", "approved", "canceled"}:
        return None, "Status must be draft, approved or canceled"

    if requested_status == "approved":
        updates["status"] = "approved"
        updates["approved_at"] = now_iso()
        updates["error"] = None
    elif requested_status:
        updates["status"] = requested_status
        updates["approved_at"] = None
        if requested_status == "draft":
            updates["error"] = None
    elif content_changed and row["status"] == "approved":
        # Editing an approved email must not slip past review.
        updates["status"] = "draft"
        updates["approved_at"] = None

    if not updates:
        return get_draft(conn, draft_id), ""
    updates["updated_at"] = now_iso()
    columns = ", ".join(f"{key} = ?" for key in updates)
    conn.execute(
        f"UPDATE email_drafts SET {columns} WHERE id = ?",
        (*updates.values(), draft_id),
    )
    action = "draft_approved" if updates.get("status") == "approved" else "draft_updated"
    if updates.get("status") == "canceled":
        action = "draft_canceled"
    log_activity(
        conn,
        "email",
        action,
        f"Draft #{draft_id}",
        {"draft_id": draft_id, "fields": list(fields.keys())},
    )
    return get_draft(conn, draft_id), ""


def delete_draft(conn: sqlite3.Connection, draft_id: int) -> bool:
    row = conn.execute(
        "SELECT status FROM email_drafts WHERE id = ?", (draft_id,)
    ).fetchone()
    if row is None or row["status"] == "sending":
        return False
    conn.execute("DELETE FROM email_drafts WHERE id = ?", (draft_id,))
    log_activity(conn, "email", "draft_deleted", f"Draft #{draft_id}")
    return True


# ---------------------------------------------------------------------------
# Sending
# ---------------------------------------------------------------------------


def _open_smtp(cfg: dict) -> smtplib.SMTP:
    context = ssl.create_default_context()
    if cfg["security"] == "ssl":
        server = smtplib.SMTP_SSL(cfg["host"], cfg["port"], timeout=25, context=context)
    else:
        server = smtplib.SMTP(cfg["host"], cfg["port"], timeout=25)
    server.ehlo()
    if cfg["security"] == "starttls":
        server.starttls(context=context)
        server.ehlo()
    if cfg["password"] and cfg["user"]:
        server.login(cfg["user"], cfg["password"])
    return server


def _build_message(cfg: dict, draft: dict, lead: dict) -> EmailMessage:
    message = EmailMessage()
    from_name = cfg["from_name"] or BUSINESS["name"]
    message["From"] = f"{from_name} <{cfg['from_email']}>"
    message["To"] = draft["to_email"]
    message["Reply-To"] = cfg["from_email"]
    message["Subject"] = draft["subject"]
    message["Date"] = formatdate(localtime=True)
    domain = cfg["from_email"].rsplit("@", 1)[-1] or "localhost"
    message["Message-ID"] = make_msgid(domain=domain)
    mailto = f"mailto:{cfg['from_email']}?subject=unsubscribe"
    unsub_url = _unsubscribe_url(draft.get("unsubscribe_token") or "")
    if unsub_url:
        message["List-Unsubscribe"] = f"<{unsub_url}>, <{mailto}>"
        message["List-Unsubscribe-Post"] = "List-Unsubscribe=One-Click"
    else:
        message["List-Unsubscribe"] = f"<{mailto}>"
    message["X-SalesTC-Lead"] = str(lead.get("id") or "")
    message["X-SalesTC-Draft"] = str(draft.get("id") or "")
    message.set_content(draft["body"])
    return message


def _record_send_failure(conn: sqlite3.Connection, draft_id: int, error: str) -> None:
    conn.execute(
        "UPDATE email_drafts SET status = 'failed', error = ?, updated_at = ? WHERE id = ?",
        (error[:600], now_iso(), draft_id),
    )
    log_activity(conn, "email", "email_failed", f"Draft #{draft_id}: {error[:200]}")


def send_approved(conn: sqlite3.Connection, limit: int | None = None) -> dict:
    cfg = smtp_config()
    if not cfg["configured"]:
        raise EmailConfigError(
            "Sending is not configured. Missing: " + ", ".join(cfg["missing"])
        )
    if (get_setting(conn, "sending_paused", "0") or "0") == "1":
        raise EmailConfigError("Sending is paused. Resume it before sending.")

    cap = int(get_setting(conn, "daily_email_cap", "25") or 25)
    counts = draft_counts(conn)
    remaining = max(0, cap - counts["sent_today"])
    if remaining == 0:
        return {
            "sent": 0, "failed": 0, "skipped": 0,
            "reason": f"Daily cap of {cap} reached.", "remaining": 0,
        }

    wanted = remaining if limit is None else max(1, min(int(limit), remaining))
    rows = conn.execute(
        """
        SELECT d.*, l.company, l.status AS lead_status, l.email_status,
               l.country
        FROM email_drafts d
        JOIN leads l ON l.id = d.lead_id
        WHERE d.status = 'approved'
          AND (d.scheduled_for IS NULL OR d.scheduled_for <= ?)
        ORDER BY d.approved_at ASC, d.id ASC
        LIMIT ?
        """,
        (date.today().isoformat(), wanted),
    ).fetchall()

    if not rows:
        return {"sent": 0, "failed": 0, "skipped": 0, "reason": "No approved drafts ready.", "remaining": remaining}

    sent = 0
    failed = 0
    skipped = 0
    error_message = ""
    local_capture = cfg["security"] == "none" and cfg["host"] in {"127.0.0.1", "localhost"}
    server: smtplib.SMTP | None = None
    try:
        server = _open_smtp(cfg)
        for row in rows:
            draft = dict(row)
            if not local_capture and _is_reserved_domain(draft["to_email"]):
                conn.execute(
                    "UPDATE email_drafts SET status = 'canceled', error = ?, updated_at = ? WHERE id = ?",
                    ("Demo/test address (reserved domain), not sent", now_iso(), draft["id"]),
                )
                skipped += 1
                continue
            if is_suppressed(conn, draft["to_email"]):
                conn.execute(
                    "UPDATE email_drafts SET status = 'canceled', error = ?, updated_at = ? WHERE id = ?",
                    ("Recipient is on the suppression list", now_iso(), draft["id"]),
                )
                skipped += 1
                continue
            if draft["lead_status"] not in SENDABLE_STATUSES:
                conn.execute(
                    "UPDATE email_drafts SET status = 'canceled', error = ?, updated_at = ? WHERE id = ?",
                    (f"Lead status is {draft['lead_status']}", now_iso(), draft["id"]),
                )
                skipped += 1
                continue
            if draft["email_status"] in BLOCKED_EMAIL_STATUSES:
                conn.execute(
                    "UPDATE email_drafts SET status = 'canceled', error = ?, updated_at = ? WHERE id = ?",
                    (f"Email is {draft['email_status']}", now_iso(), draft["id"]),
                )
                skipped += 1
                continue

            lead = {"id": draft["lead_id"], "company": draft["company"]}
            try:
                message = _build_message(cfg, draft, lead)
                server.send_message(message)
            except Exception as exc:  # noqa: BLE001 - surface the SMTP error to the user
                error_message = str(exc)
                _record_send_failure(conn, draft["id"], error_message)
                failed += 1
                break

            timestamp = now_iso()
            conn.execute(
                """
                UPDATE email_drafts
                SET status = 'sent', sent_at = ?, message_id = ?, error = NULL,
                    updated_at = ?
                WHERE id = ?
                """,
                (timestamp, str(message["Message-ID"]), timestamp, draft["id"]),
            )
            next_followup = (date.today() + timedelta(days=FOLLOWUP_DAYS)).isoformat()
            conn.execute(
                """
                UPDATE leads
                SET status = CASE WHEN status = 'new' THEN 'contacted' ELSE status END,
                    last_contacted_at = ?, next_followup_date = ?, updated_at = ?
                WHERE id = ?
                """,
                (timestamp, next_followup, timestamp, draft["lead_id"]),
            )
            log_activity(
                conn,
                "email",
                "email_sent",
                f"{draft['company']} — {draft['subject']}",
                {"draft_id": draft["id"], "lead_id": draft["lead_id"]},
            )
            sent += 1
    finally:
        if server is not None:
            try:
                server.quit()
            except Exception:  # noqa: BLE001 - the mail may already be accepted
                try:
                    server.close()
                except Exception:  # noqa: BLE001
                    pass

    log_activity(
        conn,
        "email",
        "send_batch",
        f"{sent} sent, {failed} failed, {skipped} skipped",
        {"sent": sent, "failed": failed, "skipped": skipped},
    )
    return {
        "sent": sent,
        "failed": failed,
        "skipped": skipped,
        "error": error_message or None,
        "remaining": max(0, remaining - sent),
    }


# ---------------------------------------------------------------------------
# Replies
# ---------------------------------------------------------------------------


def _decode_mime(value: str) -> str:
    if not value:
        return ""
    try:
        return str(make_header(decode_header(value))).strip()
    except (LookupError, UnicodeDecodeError, ValueError):
        return str(value).strip()


def _parse_header(raw: bytes) -> dict:
    message = message_from_bytes(raw)
    from_name, from_email = parseaddr(message.get("From", ""))
    received = message.get("Date", "")
    return {
        "from_email": (from_email or "").strip().lower(),
        "from_name": _decode_mime(from_name),
        "subject": _decode_mime(str(message.get("Subject", "") or "")),
        "message_id": str(message.get("Message-ID", "") or "").strip(),
        "in_reply_to": str(message.get("In-Reply-To", "") or "").strip(),
        "references": str(message.get("References", "") or "").strip(),
        "received_at": received,
    }


def _thread_message_ids(headers: dict) -> list[str]:
    raw = f"{headers.get('in_reply_to', '')} {headers.get('references', '')}"
    return re.findall(r"<[^>]+>", raw)


def _within_days(received_at: str, days: int) -> bool:
    if not received_at:
        return True
    try:
        parsed = parsedate_to_datetime(received_at)
    except (TypeError, ValueError, OverflowError):
        return True
    if parsed is None:
        return True
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed >= datetime.now(timezone.utc) - timedelta(days=days)


def _save_reply(
    conn: sqlite3.Connection,
    headers: dict,
    fallback_id: str,
    own_email: str,
    days: int,
) -> tuple[bool, bool]:
    """Store one inbound message. Returns (is_new, matched_a_lead)."""
    from_email = headers["from_email"]
    if not from_email or from_email == own_email:
        return False, False
    if not _within_days(headers.get("received_at", ""), days):
        return False, False
    message_id = headers["message_id"] or fallback_id
    existing = conn.execute(
        "SELECT 1 FROM email_replies WHERE message_id = ?", (message_id,)
    ).fetchone()
    if existing:
        return False, False

    lead = conn.execute(
        "SELECT * FROM leads WHERE lower(email) = ? LIMIT 1", (from_email,)
    ).fetchone()
    if lead is None:
        # A reply can come from a colleague or a forwarding address. Follow the
        # thread headers back to the draft we sent, then to its lead.
        for thread_id in _thread_message_ids(headers):
            lead = conn.execute(
                """
                SELECT l.*
                FROM email_drafts d
                JOIN leads l ON l.id = d.lead_id
                WHERE d.message_id = ?
                LIMIT 1
                """,
                (thread_id,),
            ).fetchone()
            if lead is not None:
                break
    conn.execute(
        """
        INSERT OR IGNORE INTO email_replies
            (message_id, lead_id, from_email, subject, received_at, created_at)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        (
            message_id,
            lead["id"] if lead else None,
            from_email,
            headers["subject"],
            headers["received_at"],
            now_iso(),
        ),
    )
    if lead is None:
        return True, False

    if lead["status"] not in {"replied", "qualified", "quoted", "won", "unsubscribed"}:
        timestamp = now_iso()
        conn.execute(
            """
            UPDATE leads
            SET status = 'replied', next_followup_date = ?, updated_at = ?
            WHERE id = ?
            """,
            (date.today().isoformat(), timestamp, lead["id"]),
        )
    log_activity(
        conn,
        "email",
        "reply_received",
        f"{lead['company']} — {headers['subject'][:120]}",
        {"lead_id": lead["id"], "from": from_email},
    )
    return True, True


def _check_imap_replies(
    conn: sqlite3.Connection, cfg: dict, days: int, own_email: str
) -> tuple[int, int]:
    since = (date.today() - timedelta(days=days)).strftime("%d-%b-%Y")
    mailbox = None
    matched = 0
    new_messages = 0
    failure: Exception | None = None
    try:
        if cfg["security"] == "ssl":
            mailbox = imaplib.IMAP4_SSL(cfg["host"], cfg["port"], timeout=25)
        else:
            mailbox = imaplib.IMAP4(cfg["host"], cfg["port"], timeout=25)
        mailbox.login(cfg["user"], cfg["password"])
        mailbox.select(cfg["mailbox"], readonly=True)
        # Search everything in the window, not just unseen mail: a reply read
        # in a phone app must still be recorded. Duplicates are filtered by id.
        status, data = mailbox.search(None, f'(SINCE "{since}")')
        if status != "OK":
            raise EmailConfigError("IMAP search failed")
        uids = (data[0] or b"").split()
        for uid in uids[-100:]:
            status, fetched = mailbox.fetch(
                uid,
                "(BODY.PEEK[HEADER.FIELDS (FROM SUBJECT MESSAGE-ID DATE IN-REPLY-TO REFERENCES)])",
            )
            if status != "OK" or not fetched:
                continue
            raw = b""
            for part in fetched:
                if isinstance(part, tuple) and len(part) == 2:
                    raw = part[1]
                    break
            if not raw:
                continue
            headers = _parse_header(raw)
            is_new, did_match = _save_reply(
                conn,
                headers,
                f"imap-{cfg['mailbox']}-{uid.decode()}",
                own_email,
                days,
            )
            new_messages += int(is_new)
            matched += int(did_match)
    except EmailConfigError:
        raise
    except (OSError, ssl.SSLError, imaplib.IMAP4.error) as exc:
        failure = exc
    finally:
        if mailbox is not None:
            try:
                mailbox.logout()
            except Exception:  # noqa: BLE001
                pass
    if failure is not None:
        raise EmailConfigError(f"IMAP reply check failed: {failure}") from failure
    return new_messages, matched


def _check_pop3_replies(
    conn: sqlite3.Connection, cfg: dict, days: int, own_email: str
) -> tuple[int, int]:
    seen_key = f"pop3_seen:{cfg['host']}:{cfg['port']}:{cfg['user']}"
    try:
        seen = set(json.loads(get_setting(conn, seen_key, "[]") or "[]"))
    except json.JSONDecodeError:
        seen = set()
    client = None
    matched = 0
    new_messages = 0
    failure: Exception | None = None
    try:
        if cfg["security"] == "pop3s":
            client = poplib.POP3_SSL(cfg["host"], cfg["port"], timeout=25)
        else:
            client = poplib.POP3(cfg["host"], cfg["port"], timeout=25)
        client.user(cfg["user"])
        client.pass_(cfg["password"])
        try:
            _, lines, _ = client.uidl()
            entries = []
            for line in lines[-100:]:
                parts = line.decode("utf-8", "replace").split(maxsplit=1)
                if len(parts) == 2:
                    entries.append((int(parts[0]), parts[1]))
        except poplib.error_proto:
            _, lines, _ = client.list()
            entries = [
                (int(line.split()[0]), line.decode("utf-8", "replace"))
                for line in lines[-100:]
            ]
        for number, uid in entries:
            if uid in seen:
                continue
            _, lines, _ = client.retr(number)
            raw = b"\r\n".join(lines)
            headers = _parse_header(raw)
            is_new, did_match = _save_reply(
                conn, headers, f"pop3-{uid}", own_email, days
            )
            new_messages += int(is_new)
            matched += int(did_match)
            seen.add(uid)
    except (OSError, ssl.SSLError, poplib.error_proto) as exc:
        failure = exc
    finally:
        if client is not None:
            try:
                client.quit()
            except Exception:  # noqa: BLE001
                pass
    if failure is not None:
        raise EmailConfigError(f"POP3 reply check failed: {failure}") from failure
    ordered = sorted(seen)[-5000:]
    set_setting(conn, seen_key, json.dumps(ordered))
    return new_messages, matched


def check_replies(conn: sqlite3.Connection, days: int | None = None) -> dict:
    inbox = inbox_config()
    if not inbox["configured"]:
        raise EmailConfigError(
            "Reply checking is not configured. Add IMAP or POP3 settings: "
            + ", ".join(inbox["missing"])
        )
    days = int(days or get_setting(conn, "reply_check_days", "14") or 14)
    days = max(1, min(days, 60))
    own_email = (
        smtp_config()["from_email"] or inbox["config"]["user"]
    ).lower()
    if inbox["mode"] == "imap":
        new_messages, matched = _check_imap_replies(conn, inbox["config"], days, own_email)
    else:
        new_messages, matched = _check_pop3_replies(conn, inbox["config"], days, own_email)

    log_activity(
        conn,
        "email",
        "reply_check",
        f"{new_messages} new message(s), {matched} matched to leads",
        {"new": new_messages, "matched": matched, "days": days, "mode": inbox["mode"]},
    )
    return {
        "checked": new_messages,
        "matched": matched,
        "days": days,
        "mode": inbox["mode"],
    }


# ---------------------------------------------------------------------------
# Status and setup checks
# ---------------------------------------------------------------------------


def set_paused(conn: sqlite3.Connection, paused: bool) -> dict:
    set_setting(conn, "sending_paused", "1" if paused else "0")
    log_activity(
        conn,
        "email",
        "sending_paused" if paused else "sending_resumed",
        "Outbound sending paused" if paused else "Outbound sending resumed",
    )
    return status(conn)


def status(conn: sqlite3.Connection) -> dict:
    cfg = smtp_config()
    inbox = inbox_config()
    counts = draft_counts(conn)
    cap = int(get_setting(conn, "daily_email_cap", "25") or 25)
    local_capture = cfg["security"] == "none" and cfg["host"] in {"127.0.0.1", "localhost"}
    return {
        "configured": cfg["configured"],
        "missing": cfg["missing"],
        "from_email": cfg["from_email"],
        "smtp_host": cfg["host"],
        "security": cfg["security"],
        "local_capture": local_capture,
        "mailing_address_set": bool(cfg["mailing_address"]),
        "public_base_url": cfg["public_base_url"],
        "imap_configured": imap_config()["configured"],
        "pop3_configured": pop3_config()["configured"],
        "inbox_configured": inbox["configured"],
        "inbox_mode": inbox["mode"],
        "paused": (get_setting(conn, "sending_paused", "0") or "0") == "1",
        "cap": cap,
        "sent_today": counts["sent_today"],
        "remaining": max(0, cap - counts["sent_today"]),
        "counts": counts,
        "targets": DAILY_TARGETS,
    }


def _dns_txt(domain: str) -> list[str]:
    params = urllib.parse.urlencode({"name": domain, "type": "TXT"})
    for base in ("https://cloudflare-dns.com/dns-query", "https://dns.google/resolve"):
        request = urllib.request.Request(
            f"{base}?{params}",
            headers={"Accept": "application/dns-json", "User-Agent": USER_AGENT},
        )
        try:
            with urllib.request.urlopen(request, timeout=6) as response:
                data = json.loads(response.read().decode("utf-8", "replace"))
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError):
            continue
        if data.get("Status") != 0:
            return []
        records = []
        for answer in data.get("Answer") or []:
            if answer.get("type") != 16:
                continue
            value = str(answer.get("data", "")).strip('"').replace('" "', "")
            records.append(value)
        return records
    return []


def auth_check() -> dict:
    """Check SPF, DMARC and MX with DNS-over-HTTPS; DKIM needs a selector."""
    cfg = smtp_config()
    domain = cfg["from_email"].rsplit("@", 1)[-1].lower()
    spf = next((r for r in _dns_txt(domain) if r.lower().startswith("v=spf1")), "")
    dmarc = next(
        (r for r in _dns_txt(f"_dmarc.{domain}") if r.lower().startswith("v=dmarc1")), ""
    )
    selector = _env("DKIM_SELECTOR", "default")
    dkim = next(
        (r for r in _dns_txt(f"{selector}._domainkey.{domain}") if "p=" in r), ""
    )
    return {
        "domain": domain,
        "spf": spf,
        "dmarc": dmarc,
        "dkim_selector": selector,
        "dkim": dkim,
        "spf_ok": bool(spf),
        "dmarc_ok": bool(dmarc),
        "dkim_ok": bool(dkim),
        "advice": [
            "Set SPF to authorise your sending server, for example: v=spf1 include:yourprovider.com ~all",
            "Publish DMARC at _dmarc.{} with at least p=none while testing, then move to quarantine.".format(domain),
            "DKIM is provider-specific: copy the selector from your mailbox provider and set DKIM_SELECTOR.",
        ],
    }


def test_mailbox(to_address: str | None = None) -> dict:
    """Send one test message, then prove the inbox login works.

    Safe to run before any real lead is loaded: the message only goes to the
    address given (SMTP_USER by default).
    """
    cfg = smtp_config()
    result = {
        "to": _clean(to_address) or cfg["from_email"],
        "smtp_login": False,
        "sent": False,
        "inbox_mode": None,
        "inbox_login": False,
        "found": 0,
        "errors": [],
    }
    if not cfg["configured"]:
        result["errors"].append(
            "Sending is not configured. Missing: " + ", ".join(cfg["missing"])
        )
        return result

    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    subject = f"SalesTC Sales OS mailbox test — {stamp}"
    server = None
    try:
        server = _open_smtp(cfg)
        result["smtp_login"] = True
        message = EmailMessage()
        message["From"] = f"{cfg['from_name'] or BUSINESS['name']} <{cfg['from_email']}>"
        message["To"] = result["to"]
        message["Reply-To"] = cfg["from_email"]
        message["Subject"] = subject
        message["Date"] = formatdate(localtime=True)
        message["Message-ID"] = make_msgid(domain=cfg["from_email"].rsplit("@", 1)[-1])
        message.set_content(
            "This is a test from the SalesTC Sales OS Email Agent.\n\n"
            "If you can read this, SMTP delivery works. Reply to it and the\n"
            "agency can verify IMAP reply detection.\n"
        )
        server.send_message(message)
        result["sent"] = True
    except (OSError, ssl.SSLError, smtplib.SMTPException) as exc:
        result["errors"].append(f"SMTP: {exc}")
        return result
    finally:
        if server is not None:
            try:
                server.quit()
            except (OSError, smtplib.SMTPException):
                pass

    inbox = inbox_config()
    result["inbox_mode"] = inbox["mode"]
    if not inbox["configured"]:
        result["errors"].append(
            "Inbox is not configured; replies cannot be detected yet."
        )
        return result

    cfg_in = inbox["config"]
    mailbox = None
    client = None
    try:
        if inbox["mode"] == "imap":
            if cfg_in["security"] == "ssl":
                mailbox = imaplib.IMAP4_SSL(cfg_in["host"], cfg_in["port"], timeout=25)
            else:
                mailbox = imaplib.IMAP4(cfg_in["host"], cfg_in["port"], timeout=25)
            mailbox.login(cfg_in["user"], cfg_in["password"])
            result["inbox_login"] = True
            mailbox.select(cfg_in["mailbox"], readonly=True)
            status, data = mailbox.search(None, '(SUBJECT "SalesTC Sales OS mailbox test")')
            if status == "OK" and data:
                result["found"] = len((data[0] or b"").split())
        else:
            if cfg_in["security"] == "pop3s":
                client = poplib.POP3_SSL(cfg_in["host"], cfg_in["port"], timeout=25)
            else:
                client = poplib.POP3(cfg_in["host"], cfg_in["port"], timeout=25)
            client.user(cfg_in["user"])
            client.pass_(cfg_in["password"])
            result["inbox_login"] = True
            result["found"] = client.stat()[0]
    except (OSError, ssl.SSLError, imaplib.IMAP4.error, poplib.error_proto) as exc:
        result["errors"].append(f"{inbox['mode'].upper()}: {exc}")
    finally:
        for session in (mailbox, client):
            if session is not None:
                try:
                    session.logout()
                except Exception:  # noqa: BLE001
                    pass
    return result


# ---------------------------------------------------------------------------
# Unsubscribe
# ---------------------------------------------------------------------------


def unsubscribe_target(conn: sqlite3.Connection, token: str) -> dict | None:
    token = _clean(token)
    if not token:
        return None
    row = conn.execute(
        """
        SELECT d.id AS draft_id, d.lead_id, d.to_email, l.company
        FROM email_drafts d
        LEFT JOIN leads l ON l.id = d.lead_id
        WHERE d.unsubscribe_token = ?
        LIMIT 1
        """,
        (token,),
    ).fetchone()
    if row is None:
        return None
    return {
        "email": (row["to_email"] or "").lower(),
        "company": row["company"] or row["to_email"] or "your company",
        "lead_id": row["lead_id"],
    }


def unsubscribe_by_token(conn: sqlite3.Connection, token: str) -> dict | None:
    target = unsubscribe_target(conn, token)
    if target is None:
        return None
    email = target["email"]
    add_suppression(conn, email, "Unsubscribed from an outreach email")
    if target["lead_id"]:
        conn.execute(
            "UPDATE leads SET status = 'unsubscribed', updated_at = ? WHERE id = ?",
            (now_iso(), target["lead_id"]),
        )
        conn.execute(
            "UPDATE email_drafts SET status = 'canceled', updated_at = ? "
            "WHERE lead_id = ? AND status IN ('draft', 'approved')",
            (now_iso(), target["lead_id"]),
        )
    log_activity(
        conn,
        "email",
        "unsubscribed",
        f"{target['company']} — {email}",
        {"lead_id": target["lead_id"]},
    )
    return target
