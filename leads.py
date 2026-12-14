"""The Lead Scout agent.

Free, compliant lead sourcing without paid data providers:

* CSV import with header detection, validation, dedupe and ICP scoring
* Email syntax + MX verification (DNS over HTTPS, cached per domain)
* Public website email discovery (homepage / contact / about, robots-aware)
* Suppression checks and pipeline hygiene

No LinkedIn scraping, no purchased lists, no SMTP mailbox probing.
"""

from __future__ import annotations

import csv
import html
import io
import ipaddress
import json
import re
import socket
import sqlite3
import time
import urllib.error
import urllib.parse
import urllib.request
import urllib.robotparser
from datetime import datetime, timedelta

from core.activity import log_activity, now_iso

USER_AGENT = "SalesTC-LeadScout/1.0 (+https://salestcintllogistics.netlify.app)"
MAX_IMPORT_ROWS = 5000
MAX_IMPORT_BYTES = 2_000_000
MAX_PREVIEW_ROWS = 100
DNS_CACHE_DAYS = 30
ENRICH_CACHE_DAYS = 30
REQUEST_TIMEOUT = 8
MAX_PAGE_BYTES = 1_500_000

EMAIL_RE = re.compile(
    r"^[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@"
    r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
    r"(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)+$"
)
FIND_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,24}")

FREE_MAIL_DOMAINS = {
    "gmail.com", "googlemail.com", "yahoo.com", "yahoo.co.uk", "hotmail.com",
    "outlook.com", "live.com", "msn.com", "aol.com", "icloud.com", "me.com",
    "proton.me", "protonmail.com", "gmx.com", "gmx.net", "mail.com",
    "yandex.com", "yandex.ru", "zoho.com", "rocketmail.com",
}

DISPOSABLE_DOMAINS = {
    "mailinator.com", "yopmail.com", "guerrillamail.com", "10minutemail.com",
    "tempmail.com", "temp-mail.org", "trashmail.com", "sharklasers.com",
    "getnada.com", "dispostable.com", "throwawaymail.com", "maildrop.cc",
}

BLOCKED_LOCAL_PARTS = {
    "noreply", "no-reply", "donotreply", "do-not-reply", "privacy", "abuse",
    "postmaster", "webmaster", "hostmaster", "unsubscribe", "bounce",
    "bounces", "spam", "security",
}

ROLE_PREFIXES = {
    "sales", "export", "exports", "import", "imports", "info", "contact",
    "enquiries", "enquiry", "inquiries", "inquiry", "operations", "logistics",
    "procurement", "shipping", "freight", "office", "hello", "admin",
}

BLOCKED_EMAIL_TLDS = {
    "png", "jpg", "jpeg", "gif", "svg", "webp", "css", "js", "woff", "woff2",
}

COUNTRY_WEIGHTS = {
    "nigeria": 15,
    "ghana": 12,
    "uae": 10,
    "united kingdom": 10,
    "usa": 10,
    "canada": 8,
    "australia": 8,
    "germany": 8,
    "south africa": 6,
    "kenya": 6,
    "india": 6,
    "china": 5,
    "netherlands": 6,
    "france": 6,
    "belgium": 5,
    "turkey": 5,
    "saudi arabia": 5,
}

TRADE_LABELS = {
    "importer": "Importer",
    "exporter": "Exporter",
    "both": "Importer & exporter",
    "shipper": "Shipper",
    "forwarder": "Freight forwarder",
    "carrier": "Carrier",
    "other": "Other",
}

FIELD_ALIASES = {
    "company": [
        "company", "company_name", "business", "business_name", "organization",
        "organisation", "org", "account", "account_name",
    ],
    "email": ["email", "e_mail", "email_address", "mail", "contact_email", "work_email"],
    "contact_name": [
        "contact_name", "contact_person", "contact", "full_name", "person", "name",
    ],
    "role": ["role", "title", "job_title", "position", "designation"],
    "website": ["website", "web", "url", "site", "domain", "company_website"],
    "phone": ["phone", "telephone", "mobile", "whatsapp", "phone_number", "tel"],
    "country": ["country", "location", "market", "region"],
    "trade_type": [
        "trade_type", "type", "business_type", "activity", "import_export",
        "company_type",
    ],
    "notes": ["notes", "note", "description", "comments", "remarks"],
    "source": ["source", "list", "list_name"],
}


# ---------------------------------------------------------------------------
# Normalisation and scoring
# ---------------------------------------------------------------------------


def _clean(value) -> str:
    return str(value or "").strip()


def normalize_email(value) -> str | None:
    email = _clean(value).lower().strip(".,;:<>()[]")
    return email or None


def normalize_website(value) -> str | None:
    raw = _clean(value)
    if not raw:
        return None
    if "://" not in raw:
        raw = "https://" + raw
    try:
        parsed = urllib.parse.urlparse(raw)
    except ValueError:
        return None
    host = (parsed.hostname or "").lower().strip(".")
    if not host or " " in host:
        return None
    if "." not in host and host != "localhost":
        return None
    host = host.removeprefix("www.")
    port = f":{parsed.port}" if parsed.port else ""
    return f"{host}{port}"


def website_domain(website: str | None) -> str | None:
    if not website:
        return None
    return website.split(":", 1)[0].lower().removeprefix("www.")


def _root_domain(host: str) -> str:
    parts = host.lower().split(".")
    if len(parts) <= 2:
        return host.lower()
    if ".".join(parts[-2:]) in {
        "co.uk", "com.au", "com.ng", "com.gh", "co.za", "co.nz", "com.br",
    }:
        return ".".join(parts[-3:])
    return ".".join(parts[-2:])


def normalize_country(value) -> str | None:
    raw = _clean(value)
    if not raw:
        return None
    key = raw.lower().strip(".")
    aliases = {
        "uae": "UAE",
        "u.a.e": "UAE",
        "u.a.e.": "UAE",
        "united arab emirates": "UAE",
        "dubai": "UAE",
        "uk": "United Kingdom",
        "u.k.": "United Kingdom",
        "england": "United Kingdom",
        "united kingdom": "United Kingdom",
        "usa": "USA",
        "u.s.a.": "USA",
        "us": "USA",
        "united states": "USA",
        "united states of america": "USA",
        "america": "USA",
    }
    if key in aliases:
        return aliases[key]
    return raw.title()


def normalize_trade_type(value) -> str:
    raw = _clean(value).lower()
    if not raw:
        return "other"
    if "import" in raw and "export" in raw:
        return "both"
    if raw in {"both", "importer/exporter", "import/export", "trading"}:
        return "both"
    if any(word in raw for word in ("importer", "import")):
        return "importer"
    if any(word in raw for word in ("exporter", "export")):
        return "exporter"
    if "forwarder" in raw:
        return "forwarder"
    if "carrier" in raw or "shipping line" in raw:
        return "carrier"
    if "shipper" in raw or "cargo owner" in raw:
        return "shipper"
    return "other"


def score_lead(lead: dict) -> tuple[int, str]:
    """Score a lead 0–100 against SalesTC's ideal customer profile."""
    trade = normalize_trade_type(lead.get("trade_type"))
    country = normalize_country(lead.get("country")) or ""
    text = " ".join(
        _clean(lead.get(key)) for key in ("company", "notes", "role")
    ).lower()

    score = {
        "both": 20,
        "importer": 15,
        "exporter": 15,
        "shipper": 12,
        "forwarder": 8,
        "carrier": 4,
    }.get(trade, 0)

    score += COUNTRY_WEIGHTS.get(country.lower(), 3 if country else 0)

    if re.search(r"\b(cars?|vehicles?|trucks?|buses?|automotive|auto|fleet|dealership)\b", text):
        score += 12
    if re.search(r"\b(machinery|machine|equipment|excavators?|industrial|spare parts|generators?)\b", text):
        score += 12
    if re.search(r"\b(project cargo|oversized|heavy|construction|mining)\b", text):
        score += 8
    if re.search(r"\b(medical|pharma|hospital|clinical|health)\b", text):
        score += 8
    if re.search(r"\b(agro|agricultural|farm|food|commodit\w*)\b", text):
        score += 6
    if re.search(r"\b(import|imports|importer|export|exports|exporter|trading|trade)\b", text):
        score += 4
    if re.search(r"\b(building materials|tiles|cement|steel)\b", text):
        score += 4

    if lead.get("website"):
        score += 4
    if lead.get("contact_name"):
        score += 8
    if lead.get("role"):
        score += 4
    if lead.get("phone"):
        score += 3

    email = normalize_email(lead.get("email"))
    if email and "@" in email:
        domain = email.rsplit("@", 1)[1]
        score += 2 if domain in FREE_MAIL_DOMAINS else 8

    source = _clean(lead.get("source")).lower()
    if "referral" in source or "recommend" in source:
        score += 8

    score = max(0, min(100, score))
    tier = "A" if score >= 70 else "B" if score >= 45 else "C"
    return score, tier


def email_syntax_ok(email: str | None) -> bool:
    if not email or len(email) > 254 or ".." in email:
        return False
    if email.count("@") != 1:
        return False
    local, domain = email.rsplit("@", 1)
    if not local or not domain or "." not in domain:
        return False
    return bool(EMAIL_RE.match(email))


def is_suppressed(conn: sqlite3.Connection, email: str | None) -> bool:
    if not email:
        return False
    row = conn.execute(
        "SELECT 1 FROM suppression WHERE email = ?", (email.lower(),)
    ).fetchone()
    return row is not None


def add_suppression(conn: sqlite3.Connection, email: str | None, reason: str) -> None:
    if not email:
        return
    conn.execute(
        "INSERT OR IGNORE INTO suppression (email, reason, created_at) VALUES (?, ?, ?)",
        (email.lower(), reason, now_iso()),
    )


# ---------------------------------------------------------------------------
# Lead CRUD
# ---------------------------------------------------------------------------


def _insert_lead(conn: sqlite3.Connection, data: dict, source: str) -> tuple[dict | None, str]:
    company = _clean(data.get("company"))
    if not company:
        return None, "Company name is required"

    email = normalize_email(data.get("email"))
    if email and not email_syntax_ok(email):
        return None, "Invalid email address"

    website = normalize_website(data.get("website"))
    country = normalize_country(data.get("country"))
    trade_type = normalize_trade_type(data.get("trade_type"))
    status = _clean(data.get("status")) or "new"
    if status not in {"new", "contacted", "replied", "qualified", "quoted", "won", "lost", "unsubscribed"}:
        status = "new"

    email_status = "missing" if not email else "unverified"
    email_check = None
    if email and is_suppressed(conn, email):
        email_status = "suppressed"
        email_check = "On the suppression list"
        status = "unsubscribed"

    record = {
        "company": company,
        "website": website,
        "contact_name": _clean(data.get("contact_name")) or None,
        "role": _clean(data.get("role")) or None,
        "email": email,
        "phone": _clean(data.get("phone")) or None,
        "country": country,
        "trade_type": trade_type,
        "source": _clean(data.get("source")) or source,
        "status": status,
        "notes": _clean(data.get("notes")) or None,
        "next_followup_date": _clean(data.get("next_followup_date")) or None,
        "email_status": email_status,
        "email_check": email_check,
    }
    score, tier = score_lead(record)
    record["score"] = score
    record["tier"] = tier
    timestamp = now_iso()

    try:
        cursor = conn.execute(
            """
            INSERT INTO leads
                (company, website, contact_name, role, email, phone, country,
                 trade_type, source, status, notes, next_followup_date,
                 score, tier, email_status, email_check, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                record["company"], record["website"], record["contact_name"],
                record["role"], record["email"], record["phone"], record["country"],
                record["trade_type"], record["source"], record["status"],
                record["notes"], record["next_followup_date"], record["score"],
                record["tier"], record["email_status"], record["email_check"],
                timestamp, timestamp,
            ),
        )
    except sqlite3.IntegrityError:
        return None, "A lead with that email already exists"

    row = conn.execute("SELECT * FROM leads WHERE id = ?", (cursor.lastrowid,)).fetchone()
    return dict(row), ""


def create_lead(
    conn: sqlite3.Connection,
    data: dict,
    *,
    source: str = "manual",
    log: bool = True,
) -> tuple[dict | None, bool, str]:
    lead, reason = _insert_lead(conn, data, source)
    if lead and log:
        log_activity(
            conn,
            "lead_scout",
            "lead_added",
            lead["company"],
            {"score": lead["score"], "tier": lead["tier"]},
        )
    return lead, lead is not None, reason


def update_lead(conn: sqlite3.Connection, lead_id: int, fields: dict) -> tuple[dict | None, str]:
    row = conn.execute("SELECT * FROM leads WHERE id = ?", (lead_id,)).fetchone()
    if row is None:
        return None, "Lead not found"

    updates: dict = {}

    if "status" in fields:
        status = _clean(fields.get("status"))
        if status not in {"new", "contacted", "replied", "qualified", "quoted", "won", "lost", "unsubscribed"}:
            return None, "Invalid lead status"
        updates["status"] = status
        if status == "contacted" and not row["last_contacted_at"]:
            updates["last_contacted_at"] = now_iso()
        if status == "unsubscribed":
            add_suppression(conn, row["email"], "Lead marked unsubscribed")

    if "next_followup_date" in fields:
        value = _clean(fields.get("next_followup_date")) or None
        if value and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
            return None, "next_followup_date must be YYYY-MM-DD"
        updates["next_followup_date"] = value

    if "notes" in fields:
        updates["notes"] = _clean(fields.get("notes")) or None

    if "email" in fields:
        email = normalize_email(fields.get("email"))
        if email and not email_syntax_ok(email):
            return None, "Invalid email address"
        if email and is_suppressed(conn, email):
            updates["status"] = "unsubscribed"
            updates["email_status"] = "suppressed"
            updates["email_check"] = "On the suppression list"
        elif email != row["email"]:
            updates["email_status"] = "unverified" if email else "missing"
            updates["email_check"] = None
            updates["email_checked_at"] = None
        updates["email"] = email

    if "website" in fields:
        updates["website"] = normalize_website(fields.get("website"))
    if "contact_name" in fields:
        updates["contact_name"] = _clean(fields.get("contact_name")) or None
    if "role" in fields:
        updates["role"] = _clean(fields.get("role")) or None
    if "phone" in fields:
        updates["phone"] = _clean(fields.get("phone")) or None
    if "country" in fields:
        updates["country"] = normalize_country(fields.get("country"))
    if "trade_type" in fields:
        updates["trade_type"] = normalize_trade_type(fields.get("trade_type"))

    if not updates:
        return dict(row), ""

    merged = dict(row)
    merged.update(updates)
    merged["email"] = updates.get("email", row["email"])
    score, tier = score_lead(merged)
    updates["score"] = score
    updates["tier"] = tier
    updates["updated_at"] = now_iso()

    columns = ", ".join(f"{key} = ?" for key in updates)
    conn.execute(
        f"UPDATE leads SET {columns} WHERE id = ?",
        (*updates.values(), lead_id),
    )
    log_activity(
        conn,
        "lead_scout",
        "lead_updated",
        merged.get("company") or row["company"],
        {"fields": list(fields.keys())},
    )
    updated = conn.execute("SELECT * FROM leads WHERE id = ?", (lead_id,)).fetchone()
    return dict(updated), ""


def delete_lead(conn: sqlite3.Connection, lead_id: int) -> bool:
    row = conn.execute("SELECT company FROM leads WHERE id = ?", (lead_id,)).fetchone()
    if row is None:
        return False
    conn.execute("DELETE FROM leads WHERE id = ?", (lead_id,))
    log_activity(conn, "lead_scout", "lead_deleted", row["company"], {"lead_id": lead_id})
    return True


def list_leads(
    conn: sqlite3.Connection,
    *,
    query: str | None = None,
    status: str | None = None,
    tier: str | None = None,
) -> list[dict]:
    clauses = ["1 = 1"]
    params: list = []
    if query:
        like = f"%{query.strip()}%"
        clauses.append(
            "(company LIKE ? OR email LIKE ? OR contact_name LIKE ? OR country LIKE ? OR website LIKE ?)"
        )
        params.extend([like] * 5)
    if status:
        clauses.append("status = ?")
        params.append(status)
    if tier:
        clauses.append("tier = ?")
        params.append(tier)
    rows = conn.execute(
        f"SELECT * FROM leads WHERE {' AND '.join(clauses)} "
        "ORDER BY score DESC, updated_at DESC, id DESC",
        tuple(params),
    ).fetchall()
    return [dict(row) for row in rows]


def lead_stats(conn: sqlite3.Connection) -> dict:
    def scalar(sql: str, params: tuple = ()) -> int:
        row = conn.execute(sql, params).fetchone()
        return int(row[0]) if row else 0

    countries = [
        {"country": row["country"], "count": row["count"]}
        for row in conn.execute(
            """
            SELECT country, COUNT(*) AS count FROM leads
            WHERE country IS NOT NULL AND country <> ''
            GROUP BY country ORDER BY count DESC LIMIT 5
            """
        ).fetchall()
    ]
    last_import = conn.execute(
        "SELECT * FROM import_batches ORDER BY id DESC LIMIT 1"
    ).fetchone()
    return {
        "total": scalar("SELECT COUNT(*) FROM leads"),
        "tier_a": scalar("SELECT COUNT(*) FROM leads WHERE tier = 'A'"),
        "tier_b": scalar("SELECT COUNT(*) FROM leads WHERE tier = 'B'"),
        "tier_c": scalar("SELECT COUNT(*) FROM leads WHERE tier = 'C'"),
        "missing_email": scalar(
            "SELECT COUNT(*) FROM leads WHERE email IS NULL OR email = ''"
        ),
        "unverified": scalar(
            "SELECT COUNT(*) FROM leads WHERE email IS NOT NULL AND email <> '' "
            "AND email_status IN ('unverified', 'unknown')"
        ),
        "valid": scalar("SELECT COUNT(*) FROM leads WHERE email_status = 'valid'"),
        "invalid": scalar(
            "SELECT COUNT(*) FROM leads WHERE email_status IN ('invalid', 'risky')"
        ),
        "suppressed": scalar("SELECT COUNT(*) FROM leads WHERE email_status = 'suppressed'"),
        "countries": countries,
        "last_import": dict(last_import) if last_import else None,
    }


def rescore_all(conn: sqlite3.Connection) -> int:
    rows = conn.execute("SELECT * FROM leads").fetchall()
    for row in rows:
        score, tier = score_lead(dict(row))
        email_status = row["email_status"]
        if not row["email"]:
            email_status = "missing"
        conn.execute(
            "UPDATE leads SET score = ?, tier = ?, email_status = ? WHERE id = ?",
            (score, tier, email_status, row["id"]),
        )
    return len(rows)


# ---------------------------------------------------------------------------
# Email verification (DNS over HTTPS, cached)
# ---------------------------------------------------------------------------


def _doh_query(domain: str, record_type: str) -> dict | None:
    params = urllib.parse.urlencode({"name": domain, "type": record_type})
    for base in ("https://cloudflare-dns.com/dns-query", "https://dns.google/resolve"):
        request = urllib.request.Request(
            f"{base}?{params}",
            headers={"Accept": "application/dns-json", "User-Agent": USER_AGENT},
        )
        try:
            with urllib.request.urlopen(request, timeout=5) as response:
                data = json.loads(response.read().decode("utf-8", "replace"))
            if data.get("Status") in (0, 3):
                return data
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError):
            continue
    return None


def _cached_domain(conn: sqlite3.Connection, domain: str) -> dict | None:
    row = conn.execute(
        "SELECT * FROM domain_checks WHERE domain = ?", (domain,)
    ).fetchone()
    if row is None:
        return None
    try:
        checked = datetime.fromisoformat(row["checked_at"])
    except ValueError:
        return None
    if datetime.now() - checked > timedelta(days=DNS_CACHE_DAYS):
        return None
    return {"has_mx": bool(row["has_mx"]), "detail": row["detail"] or ""}


def _cache_domain(conn: sqlite3.Connection, domain: str, has_mx: bool, detail: str) -> None:
    conn.execute(
        """
        INSERT INTO domain_checks (domain, has_mx, detail, checked_at)
        VALUES (?, ?, ?, ?)
        ON CONFLICT(domain) DO UPDATE SET
            has_mx = excluded.has_mx,
            detail = excluded.detail,
            checked_at = excluded.checked_at
        """,
        (domain, 1 if has_mx else 0, detail, now_iso()),
    )


def check_domain(conn: sqlite3.Connection, domain: str) -> dict | None:
    """Return {has_mx, detail} or None when DNS could not be reached."""
    cached = _cached_domain(conn, domain)
    if cached:
        return cached

    mx = _doh_query(domain, "MX")
    if mx is not None:
        if mx.get("Status") == 3:
            _cache_domain(conn, domain, False, "Domain does not exist")
            return {"has_mx": False, "detail": "Domain does not exist"}
        answers = mx.get("Answer") or []
        mx_records = [item for item in answers if item.get("type") == 15]
        if mx_records:
            values = []
            null_mx = False
            for item in mx_records:
                data = _clean(item.get("data"))
                target = data.split()[-1].rstrip(".") if data else ""
                if not target or target == ".":
                    null_mx = True
                else:
                    values.append(target)
            if values:
                detail = "MX record found: " + ", ".join(values[:2])
                _cache_domain(conn, domain, True, detail)
                return {"has_mx": True, "detail": detail}
            if null_mx:
                _cache_domain(conn, domain, False, "Null MX — domain does not accept email")
                return {"has_mx": False, "detail": "Null MX — domain does not accept email"}

        # No MX: RFC 5321 allows delivery to an A/AAAA record as fallback.
        a = _doh_query(domain, "A")
        if a is not None and a.get("Status") == 0 and any(
            item.get("type") == 1 for item in (a.get("Answer") or [])
        ):
            detail = "No MX record; using A record fallback"
            _cache_domain(conn, domain, True, detail)
            return {"has_mx": True, "detail": detail}
        if a is not None:
            detail = "No mail exchanger found"
            _cache_domain(conn, domain, False, detail)
            return {"has_mx": False, "detail": detail}

    return None


def verify_email_address(conn: sqlite3.Connection, email: str | None) -> dict:
    email = normalize_email(email)
    if not email:
        return {"email": None, "status": "missing", "detail": "No email on file"}
    if not email_syntax_ok(email):
        return {"email": email, "status": "invalid", "detail": "Invalid email syntax"}
    if is_suppressed(conn, email):
        return {"email": email, "status": "suppressed", "detail": "On the suppression list"}

    local, domain = email.rsplit("@", 1)
    if domain in DISPOSABLE_DOMAINS:
        return {"email": email, "status": "risky", "detail": "Disposable email domain"}

    result = check_domain(conn, domain)
    if result is None:
        return {
            "email": email,
            "status": "unknown",
            "detail": "Could not reach DNS; try again later",
        }

    if result["has_mx"]:
        detail = result["detail"]
        if local in ROLE_PREFIXES:
            detail += " · role address"
        return {"email": email, "status": "valid", "detail": detail}
    return {"email": email, "status": "invalid", "detail": result["detail"]}


def verify_lead(conn: sqlite3.Connection, lead_id: int) -> dict:
    row = conn.execute("SELECT * FROM leads WHERE id = ?", (lead_id,)).fetchone()
    if row is None:
        return {"ok": False, "error": "Lead not found"}

    result = verify_email_address(conn, row["email"])
    timestamp = now_iso()
    status = row["status"]
    if result["status"] == "suppressed":
        status = "unsubscribed"

    conn.execute(
        """
        UPDATE leads SET email_status = ?, email_check = ?, email_checked_at = ?,
                         status = ?, updated_at = ?
        WHERE id = ?
        """,
        (result["status"], result["detail"], timestamp, status, timestamp, lead_id),
    )
    log_activity(
        conn,
        "lead_scout",
        "email_verified",
        f"{row['company']} — {result['status']}: {result['detail']}",
        {"lead_id": lead_id, "status": result["status"]},
    )
    updated = conn.execute("SELECT * FROM leads WHERE id = ?", (lead_id,)).fetchone()
    return {"ok": True, "lead": dict(updated), **result}


def bulk_verify(conn: sqlite3.Connection, limit: int = 25) -> dict:
    limit = max(1, min(int(limit), 50))
    rows = conn.execute(
        """
        SELECT * FROM leads
        WHERE email IS NOT NULL AND email <> ''
          AND email_status IN ('unverified', 'unknown')
        ORDER BY score DESC, id ASC
        LIMIT ?
        """,
        (limit,),
    ).fetchall()
    counts = {"valid": 0, "invalid": 0, "risky": 0, "suppressed": 0, "unknown": 0}
    for row in rows:
        result = verify_lead(conn, row["id"])
        status = result.get("status", "unknown")
        counts[status] = counts.get(status, 0) + 1

    log_activity(
        conn,
        "lead_scout",
        "bulk_verify",
        f"Verified {len(rows)} email(s): "
        + ", ".join(f"{count} {status}" for status, count in counts.items() if count),
        counts,
    )
    return {"checked": len(rows), **counts}


# ---------------------------------------------------------------------------
# Public website email discovery
# ---------------------------------------------------------------------------


class EnrichError(Exception):
    pass


class _SafeRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        parsed = urllib.parse.urlparse(newurl)
        _assert_public_host(parsed.hostname or "")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


_OPENER = urllib.request.build_opener(_SafeRedirectHandler)


def _assert_public_host(host: str) -> None:
    if not host:
        raise EnrichError("Website has no host")
    if host == "localhost" or host.endswith(".local"):
        raise EnrichError("Refusing to fetch a local address")
    try:
        addresses = socket.getaddrinfo(host, None)
    except OSError as exc:
        raise EnrichError("Could not resolve the website host") from exc
    for info in addresses:
        try:
            ip = ipaddress.ip_address(info[4][0])
        except ValueError:
            continue
        if not ip.is_global:
            raise EnrichError("Refusing to fetch a private or local address")


def _http_get(
    url: str,
    *,
    require_html: bool = True,
    timeout: int = REQUEST_TIMEOUT,
) -> tuple[str, str]:
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme not in {"http", "https"}:
        raise EnrichError("Unsupported URL scheme")
    _assert_public_host(parsed.hostname or "")
    request = urllib.request.Request(
        url,
        headers={
            "User-Agent": USER_AGENT,
            "Accept": "text/html,application/xhtml+xml,text/plain;q=0.9,*/*;q=0.1",
        },
    )
    try:
        with _OPENER.open(request, timeout=timeout) as response:
            content_type = response.headers.get("Content-Type", "")
            if require_html and content_type and not any(
                kind in content_type for kind in ("text/html", "text/plain", "application/xhtml")
            ):
                raise EnrichError(f"Unexpected content type: {content_type.split(';')[0]}")
            raw = response.read(MAX_PAGE_BYTES)
            charset = response.headers.get_content_charset() or "utf-8"
            return response.geturl(), raw.decode(charset, "replace")
    except urllib.error.HTTPError as exc:
        raise EnrichError(f"Website returned HTTP {exc.code}") from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise EnrichError("Website could not be reached") from exc


def _extract_emails(text: str, site_host: str) -> list[str]:
    decoded = html.unescape(text)
    found = set()
    for match in FIND_EMAIL_RE.findall(decoded):
        email = match.lower().strip(".,;:<>()[]'\"")
        if len(email) > 100 or not email_syntax_ok(email):
            continue
        local, domain = email.rsplit("@", 1)
        if domain.rsplit(".", 1)[-1] in BLOCKED_EMAIL_TLDS:
            continue
        if domain in {"example.com", "example.org", "example.net"} or domain.endswith(".example"):
            continue
        if domain.endswith(("sentry.io", "wixpress.com", "cloudflare.com")):
            continue
        if local in BLOCKED_LOCAL_PARTS:
            continue
        found.add(email)

    site_root = _root_domain(site_host)

    def preference(email: str) -> int:
        local, domain = email.rsplit("@", 1)
        value = 0
        if _root_domain(domain) == site_root:
            value += 60
        if local in ROLE_PREFIXES:
            value += 40
        if "." in local:
            value += 5
        return value

    return sorted(found, key=preference, reverse=True)


def enrich_lead(conn: sqlite3.Connection, lead_id: int) -> dict:
    row = conn.execute("SELECT * FROM leads WHERE id = ?", (lead_id,)).fetchone()
    if row is None:
        return {"ok": False, "error": "Lead not found"}
    lead = dict(row)
    if lead["email"]:
        return {"ok": False, "error": "Lead already has an email address", "lead": lead}
    if not lead["website"]:
        return {"ok": False, "error": "Lead has no website to check", "lead": lead}

    host = website_domain(lead["website"])
    if not host:
        return {"ok": False, "error": "Lead website is not valid", "lead": lead}

    pages_checked: list[str] = []
    emails: list[str] = []
    robots: urllib.robotparser.RobotFileParser | None = None
    detail = "No public email found on the website"
    try:
        base = f"https://{host}"
        _assert_public_host(host)
        try:
            robots_url, robots_text = _http_get(
                base + "/robots.txt", require_html=False, timeout=4
            )
            robots = urllib.robotparser.RobotFileParser()
            robots.set_url(robots_url)
            robots.parse(robots_text.splitlines())
        except EnrichError:
            robots = None

        candidates = [base + "/", base + "/contact", base + "/contact-us", base + "/about"]
        for url in candidates:
            if len(emails) >= 6:
                break
            if robots and not robots.can_fetch(USER_AGENT, url):
                continue
            try:
                final_url, page = _http_get(url)
            except EnrichError:
                continue
            pages_checked.append(final_url)
            for email in _extract_emails(page, host):
                if email not in emails:
                    emails.append(email)
            time.sleep(0.4)

        if emails:
            email = emails[0]
            verification = verify_email_address(conn, email)
            timestamp = now_iso()
            score, tier = score_lead({**lead, "email": email})
            conn.execute(
                """
                UPDATE leads SET email = ?, email_status = ?, email_check = ?,
                                 email_checked_at = ?, last_enriched_at = ?,
                                 score = ?, tier = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    email, verification["status"],
                    f"Found on website · {verification['detail']}",
                    timestamp, timestamp, score, tier, timestamp, lead_id,
                ),
            )
            log_activity(
                conn,
                "lead_scout",
                "email_discovered",
                f"{lead['company']} — {email}",
                {"lead_id": lead_id, "pages": pages_checked[:3]},
            )
            updated = conn.execute("SELECT * FROM leads WHERE id = ?", (lead_id,)).fetchone()
            return {
                "ok": True,
                "found": True,
                "lead": dict(updated),
                "email": email,
                "status": verification["status"],
                "detail": verification["detail"],
                "pages_checked": pages_checked,
            }
    except EnrichError as exc:
        detail = str(exc)
    except Exception as exc:  # noqa: BLE001 - one bad site must not stop the batch
        detail = f"Website check failed: {exc}"

    timestamp = now_iso()
    conn.execute(
        "UPDATE leads SET last_enriched_at = ?, email_check = ?, updated_at = ? WHERE id = ?",
        (timestamp, detail, timestamp, lead_id),
    )
    log_activity(
        conn,
        "lead_scout",
        "email_not_found",
        f"{lead['company']} — {detail}",
        {"lead_id": lead_id},
    )
    return {"ok": True, "found": False, "lead": lead, "detail": detail, "pages_checked": pages_checked}


def bulk_enrich(conn: sqlite3.Connection, limit: int = 3) -> dict:
    limit = max(1, min(int(limit), 5))
    cutoff = (datetime.now() - timedelta(days=ENRICH_CACHE_DAYS)).isoformat(timespec="seconds")
    rows = conn.execute(
        """
        SELECT id, company FROM leads
        WHERE (email IS NULL OR email = '')
          AND website IS NOT NULL AND website <> ''
          AND (last_enriched_at IS NULL OR last_enriched_at < ?)
        ORDER BY score DESC, id ASC
        LIMIT ?
        """,
        (cutoff, limit),
    ).fetchall()
    results = []
    for row in rows:
        result = enrich_lead(conn, row["id"])
        results.append(
            {
                "id": row["id"],
                "company": row["company"],
                "found": bool(result.get("found")),
                "email": result.get("email"),
                "detail": result.get("detail") or result.get("error", ""),
            }
        )
    found = sum(1 for item in results if item["found"])
    log_activity(
        conn,
        "lead_scout",
        "bulk_enrich",
        f"Checked {len(results)} website(s); found {found} email(s)",
        {"checked": len(results), "found": found},
    )
    return {"checked": len(results), "found": found, "results": results}


# ---------------------------------------------------------------------------
# CSV import
# ---------------------------------------------------------------------------


def _normalize_header(value: str) -> str:
    value = value.lstrip("\ufeff").strip().lower()
    value = re.sub(r"[^a-z0-9]+", "_", value)
    return value.strip("_")


def _map_headers(headers: list[str]) -> dict:
    normalized = {header: _normalize_header(header) for header in headers}
    used: set[str] = set()
    mapping: dict[str, str] = {}
    for field in (
        "company", "email", "contact_name", "role", "website", "phone",
        "country", "trade_type", "notes", "source",
    ):
        for header in headers:
            if header in used:
                continue
            if normalized[header] in FIELD_ALIASES[field]:
                mapping[field] = header
                used.add(header)
                break

    # A single "name" column often means the company when no company column exists.
    if "company" not in mapping:
        for header in headers:
            if header not in used and normalized[header] == "name":
                mapping["company"] = header
                used.add(header)
                break
    return mapping


def _split_csv(csv_text: str) -> tuple[list[dict], dict, list[str]]:
    if not csv_text or not csv_text.strip():
        raise ValueError("CSV is empty. Paste rows or choose a file.")
    if len(csv_text.encode("utf-8")) > MAX_IMPORT_BYTES:
        raise ValueError("CSV is larger than 2 MB. Split it into smaller files.")
    text = csv_text.lstrip("\ufeff")
    sample = text[:8192]
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",;\t")
    except csv.Error:
        dialect = csv.excel
    reader = csv.reader(io.StringIO(text), dialect)
    try:
        headers = next(reader)
    except StopIteration as exc:
        raise ValueError("CSV has no header row.") from exc
    headers = [header.strip() for header in headers]
    if not any(headers):
        raise ValueError("CSV has no header row.")

    mapping = _map_headers(headers)
    if "company" not in mapping:
        raise ValueError(
            "Could not find a company column. Rename it to company or download the template."
        )

    rows: list[dict] = []
    for values in reader:
        if not any(_clean(value) for value in values):
            continue
        row = {}
        for field, header in mapping.items():
            try:
                index = headers.index(header)
            except ValueError:
                continue
            row[field] = _clean(values[index]) if index < len(values) else ""
        rows.append(row)
        if len(rows) >= MAX_IMPORT_ROWS:
            break
    if not rows:
        raise ValueError("CSV has a header but no data rows.")
    return rows, mapping, headers


def _existing_keys(conn: sqlite3.Connection) -> tuple[set[str], set[str], set[str]]:
    emails: set[str] = set()
    domains: set[str] = set()
    companies: set[str] = set()
    for row in conn.execute("SELECT company, email, website, country FROM leads"):
        if row["email"]:
            emails.add(row["email"].lower())
        domain = website_domain(row["website"])
        if domain:
            domains.add(domain)
        companies.add(
            f"{_clean(row['company']).lower()}|{_clean(row['country']).lower()}"
        )
    return emails, domains, companies


def _prepare_rows(conn: sqlite3.Connection, rows: list[dict]) -> list[dict]:
    suppressed = {
        row["email"].lower()
        for row in conn.execute("SELECT email FROM suppression").fetchall()
    }
    emails, domains, companies = _existing_keys(conn)
    prepared = []

    for index, raw in enumerate(rows, start=2):
        company = _clean(raw.get("company"))
        email = normalize_email(raw.get("email"))
        website = normalize_website(raw.get("website"))
        country = normalize_country(raw.get("country"))
        trade_type = normalize_trade_type(raw.get("trade_type"))
        domain = website_domain(website)
        company_key = f"{company.lower()}|{(country or '').lower()}"

        action = "new"
        reason = ""

        if not company:
            action, reason = "invalid", "Missing company name"
        elif email and not email_syntax_ok(email):
            action, reason = "invalid", "Invalid email format"
        elif email and email in suppressed:
            action, reason = "invalid", "Email is on the suppression list"
        elif email and email in emails:
            action, reason = "duplicate", "Email already in the pipeline"
        elif domain and domain in domains:
            action, reason = "duplicate", "Website already in the pipeline"
        elif company_key in companies:
            action, reason = "duplicate", "Company and country already in the pipeline"

        record = {
            "row": index,
            "company": company,
            "website": website,
            "contact_name": _clean(raw.get("contact_name")) or None,
            "role": _clean(raw.get("role")) or None,
            "email": email,
            "phone": _clean(raw.get("phone")) or None,
            "country": country,
            "trade_type": trade_type,
            "notes": _clean(raw.get("notes")) or None,
            "source": _clean(raw.get("source")) or "",
            "action": action,
            "reason": reason,
        }
        score, tier = score_lead(record)
        record["score"] = score
        record["tier"] = tier

        if action == "new":
            if email:
                emails.add(email)
            if domain:
                domains.add(domain)
            companies.add(company_key)

        prepared.append(record)
    return prepared


def build_preview(conn: sqlite3.Connection, csv_text: str) -> dict:
    rows, mapping, headers = _split_csv(csv_text)
    prepared = _prepare_rows(conn, rows)
    summary = {
        "rows": len(prepared),
        "new": sum(1 for row in prepared if row["action"] == "new"),
        "duplicate": sum(1 for row in prepared if row["action"] == "duplicate"),
        "invalid": sum(1 for row in prepared if row["action"] == "invalid"),
    }
    return {
        "summary": summary,
        "mapping": {field: header for field, header in mapping.items()},
        "headers": headers,
        "rows": prepared[:MAX_PREVIEW_ROWS],
        "truncated": len(prepared) > MAX_PREVIEW_ROWS,
    }


def import_csv(
    conn: sqlite3.Connection,
    csv_text: str,
    *,
    source: str = "CSV import",
    filename: str | None = None,
) -> dict:
    rows, _mapping, _headers = _split_csv(csv_text)
    prepared = _prepare_rows(conn, rows)
    source = _clean(source) or "CSV import"
    imported = 0
    skipped = 0

    for row in prepared:
        if row["action"] != "new":
            continue
        lead, _reason = _insert_lead(conn, row, source)
        if lead is not None:
            imported += 1
        else:
            skipped += 1

    summary = {
        "rows": len(prepared),
        "imported": imported,
        "skipped": skipped,
        "duplicates": sum(1 for row in prepared if row["action"] == "duplicate"),
        "invalid": sum(1 for row in prepared if row["action"] == "invalid"),
    }
    cursor = conn.execute(
        """
        INSERT INTO import_batches
            (filename, source, rows, imported, duplicates, invalid, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (
            filename, source, summary["rows"], imported, summary["duplicates"],
            summary["invalid"], now_iso(),
        ),
    )
    summary["batch_id"] = cursor.lastrowid
    log_activity(
        conn,
        "lead_scout",
        "csv_import",
        f"{imported} lead(s) imported from {filename or source}",
        summary,
    )
    return summary


def template_csv() -> str:
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(
        ["company", "website", "contact_name", "role", "email", "phone",
         "country", "trade_type", "notes"]
    )
    writer.writerow(
        ["Example Auto Importer", "example.com", "Jane Doe", "Procurement Manager",
         "jane@example.com", "+234 800 000 0000", "Nigeria", "importer",
         "Imports used vehicles from the USA, 10 units a month"]
    )
    writer.writerow(
        ["Example Project Cargo", "example.org", "John Smith", "Operations Director",
         "john@example.org", "+44 20 0000 0000", "United Kingdom", "exporter",
         "Ships heavy machinery and project cargo to West Africa"]
    )
    return buffer.getvalue()
