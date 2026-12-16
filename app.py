#!/usr/bin/env python3
"""SalesTC Sales OS — local web app and API.

Usage:
    python app.py serve            # dashboard at http://127.0.0.1:8787
    python app.py initdb --demo    # create database + demo pipeline
    python app.py plan             # generate today's task list
    python app.py digest           # write today's end-of-day report
    python app.py status           # print a quick summary
"""

from __future__ import annotations

import argparse
import base64
import html
import json
import mimetypes
import os
import re
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from core import emailer, leads, manager, social
from core.config import BUSINESS, BASE_DIR, TASK_CATEGORIES, load_env
from core.db import get_conn, init_db, row_to_dict, rows_to_dicts
from core.scheduler import DailyScheduler

STATIC_DIR = BASE_DIR / "static"
MAX_BODY_BYTES = 5_000_000
TASK_ID_RE = re.compile(r"^/api/tasks/(\d+)$")
LEAD_ID_RE = re.compile(r"^/api/leads/(\d+)$")
LEAD_VERIFY_RE = re.compile(r"^/api/leads/(\d+)/verify$")
LEAD_ENRICH_RE = re.compile(r"^/api/leads/(\d+)/enrich$")
DRAFT_ID_RE = re.compile(r"^/api/drafts/(\d+)$")
POST_ID_RE = re.compile(r"^/api/social/(\d+)$")
UNSUBSCRIBE_RE = re.compile(r"^/u/([A-Za-z0-9_-]{8,80})/?$")
POSTER_RE = re.compile(r"^/p/(salesatintlogistics-campaign-poster(?:-square)?\.png)$")


def _dashboard_auth():
    user = os.environ.get("DASHBOARD_USER", "salesatintlogistics").strip() or "salesatintlogistics"
    password = os.environ.get("DASHBOARD_PASSWORD", "")
    return user, password


def _is_public_path(path: str) -> bool:
    # Unsubscribe links must work from a prospect's inbox without a password.
    # /u/health-check is a harmless public probe used by hosts.
    # /p/ serves only the two campaign poster files so the user can open them
    # on a phone without logging into the dashboard.
    return (
        path == "/u/health-check"
        or bool(UNSUBSCRIBE_RE.match(path))
        or bool(POSTER_RE.match(path))
    )


def _seed_unsubscribe_tokens(conn) -> None:
    """Keep hosted unsubscribe links valid without committing the live DB.

    UNSUB_SEED accepts one entry per line: token|email|company
    Only missing tokens are inserted, so a restart cannot break a sent link.
    """
    raw = os.environ.get("UNSUB_SEED", "").strip()
    if not raw:
        return
    from core.activity import now_iso

    ts = now_iso()
    for line in raw.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        parts = [part.strip() for part in line.split("|")]
        if len(parts) < 2 or not parts[0] or not parts[1]:
            continue
        token, email = parts[0], parts[1].lower()
        company = parts[2] if len(parts) > 2 and parts[2] else email
        if conn.execute(
            "SELECT 1 FROM email_drafts WHERE unsubscribe_token = ?", (token,)
        ).fetchone():
            continue
        row = conn.execute("SELECT id FROM leads WHERE email = ?", (email,)).fetchone()
        if row:
            lead_id = row["id"]
        else:
            lead_id = conn.execute(
                "INSERT INTO leads (company, email, source, status, created_at, "
                "updated_at, email_status) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (company, email, "unsubscribe-seed", "contacted", ts, ts, "verified"),
            ).lastrowid
        conn.execute(
            "INSERT INTO email_drafts (lead_id, to_email, subject, body, status, "
            "created_at, updated_at, unsubscribe_token) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                lead_id,
                email,
                "Outreach (unsubscribe seed)",
                "This record keeps the unsubscribe link valid.",
                "sent",
                ts,
                ts,
                token,
            ),
        )


def bootstrap() -> Path:
    """Create/migrate the database and keep scores in sync with the ICP."""
    path = init_db()
    with get_conn() as conn:
        _seed_unsubscribe_tokens(conn)
        leads.rescore_all(conn)
    return path


class SalesOSHandler(BaseHTTPRequestHandler):
    server_version = "SalesTCOffice/0.1"
    protocol_version = "HTTP/1.1"

    # Keep the console readable: the dashboard polls every minute.
    def log_message(self, fmt: str, *args) -> None:
        return

    def _require_auth(self) -> bool:
        path = urlparse(self.path).path
        if _is_public_path(path):
            return True
        user, password = _dashboard_auth()
        if not password:
            # No password configured: allow local use but warn once per process.
            if not getattr(self.server, "_auth_warned", False):
                host = os.environ.get("SALES_HOST", "127.0.0.1")
                if host not in {"127.0.0.1", "localhost"}:
                    print("[warn] DASHBOARD_PASSWORD is not set. Set it before public hosting.", file=sys.stderr)
                self.server._auth_warned = True
            return True
        header = self.headers.get("Authorization", "")
        if header.startswith("Basic "):
            try:
                raw = base64.b64decode(header.split(" ", 1)[1]).decode("utf-8")
            except Exception:
                raw = ""
            name, _, given = raw.partition(":")
            if name == user and given == password:
                return True
        body = b"Authentication required."
        self.send_response(401)
        self.send_header("WWW-Authenticate", 'Basic realm="SalesTC Sales OS"')
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)
        return False

    # ---------- helpers ----------

    def _send(
        self,
        body: bytes,
        content_type: str,
        status: int = 200,
        extra_headers: dict | None = None,
    ) -> None:
        try:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header(
                "Content-Security-Policy",
                "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
                "img-src 'self' data:; connect-src 'self'",
            )
            for key, value in (extra_headers or {}).items():
                self.send_header(key, value)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _json(self, data, status: int = 200) -> None:
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self._send(body, "application/json; charset=utf-8", status)

    def _error(self, message: str, status: int = 400) -> None:
        self._json({"error": message}, status)

    def _read_json(self) -> dict:
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0:
            return {}
        if length > MAX_BODY_BYTES:
            raise ValueError("Request body is too large.")
        raw = self.rfile.read(length)
        try:
            data = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise ValueError("Invalid JSON body.") from exc
        if not isinstance(data, dict):
            raise ValueError("JSON body must be an object.")
        return data

    def _day(self) -> str | None:
        query = parse_qs(urlparse(self.path).query)
        value = (query.get("date") or [None])[0]
        if value and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
            raise ValueError("date must be YYYY-MM-DD")
        return value

    def _unsubscribe_page(
        self, target: dict | None, *, done: bool = False, invalid: bool = False
    ) -> str:
        name = html.escape(BUSINESS["name"])
        email = html.escape(target["email"]) if target else ""
        company = html.escape(target["company"]) if target else ""
        if invalid:
            body = (
                "<h1>Link not recognised</h1>"
                "<p>This unsubscribe link is invalid or has already been removed. "
                f"If you still receive email from {name}, reply to that email with "
                "&ldquo;unsubscribe&rdquo; and we will remove you.</p>"
            )
        elif done:
            body = (
                "<div class='tick'>✓</div>"
                "<h1>You are unsubscribed</h1>"
                f"<p><strong>{email}</strong> has been added to our permanent "
                "suppression list. You will not receive further outreach from "
                f"{name}.</p>"
            )
        else:
            body = (
                "<h1>Unsubscribe</h1>"
                f"<p>Stop outreach emails to <strong>{email}</strong>"
                f" ({company})?</p>"
                "<form method='post'><button type='submit'>Yes, unsubscribe me</button></form>"
                "<p class='small'>This only affects sales outreach. It does not cancel "
                "an active shipment or quote conversation.</p>"
            )
        return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Unsubscribe — {name}</title>
<style>
  body {{ margin:0; min-height:100vh; display:grid; place-items:center;
         background:#f2f4f7; color:#101828;
         font-family:Inter,system-ui,-apple-system,"Segoe UI",Roboto,sans-serif; }}
  main {{ background:#fff; border:1px solid #e4e7ec; border-radius:16px;
          padding:32px; width:min(520px,calc(100vw - 32px));
          box-shadow:0 12px 30px rgba(11,37,69,.12); }}
  h1 {{ font-size:22px; margin:0 0 10px; letter-spacing:-.02em; }}
  p {{ color:#475467; font-size:14px; line-height:1.6; margin:0 0 14px; }}
  .small {{ font-size:12px; color:#98a2b3; margin-top:18px; }}
  .tick {{ width:44px; height:44px; border-radius:50%; display:grid;
           place-items:center; background:#e8f8f0; color:#027a48;
           font-size:22px; font-weight:800; margin-bottom:14px; }}
  button {{ appearance:none; border:0; border-radius:10px; padding:11px 16px;
            background:#0b2545; color:#fff; font:inherit; font-weight:600;
            cursor:pointer; }}
  button:hover {{ background:#13315c; }}
  .brand {{ font-size:12px; font-weight:700; letter-spacing:.06em;
            text-transform:uppercase; color:#b54708; margin-bottom:18px; }}
</style>
</head>
<body>
<main>
  <div class="brand">{name}</div>
  {body}
</main>
</body>
</html>"""

    # ---------- HTTP verbs ----------

    def do_HEAD(self) -> None:
        self.do_GET()

    def do_GET(self) -> None:
        if not self._require_auth():
            return
        path = urlparse(self.path).path
        try:
            if path == "/api/health":
                self._json({"ok": True, "business": BUSINESS["short_name"]})
                return

            if path == "/api/overview":
                with get_conn() as conn:
                    self._json(manager.overview(conn, self._day()))
                return

            if path == "/api/tasks":
                with get_conn() as conn:
                    self._json({"tasks": manager.list_tasks(conn, self._day())})
                return

            if path == "/api/leads/template.csv":
                body = leads.template_csv().encode("utf-8-sig")
                self._send(
                    body,
                    "text/csv; charset=utf-8",
                    200,
                    {"Content-Disposition": 'attachment; filename="salestc-leads-template.csv"'},
                )
                return

            if path == "/api/leads":
                query = parse_qs(urlparse(self.path).query)
                q = (query.get("q") or [None])[0]
                status = (query.get("status") or [None])[0]
                tier = (query.get("tier") or [None])[0]
                with get_conn() as conn:
                    items = leads.list_leads(conn, query=q, status=status, tier=tier)
                    today = manager.today_str()
                    for lead in items:
                        lead["followup_due"] = bool(
                            lead["next_followup_date"]
                            and lead["next_followup_date"] <= today
                            and lead["status"] in ("contacted", "replied", "qualified", "quoted")
                        )
                    self._json({"leads": items, "stats": leads.lead_stats(conn)})
                return

            if path == "/api/drafts":
                query = parse_qs(urlparse(self.path).query)
                status = (query.get("status") or [None])[0]
                with get_conn() as conn:
                    self._json(
                        {
                            "drafts": emailer.list_drafts(conn, status=status),
                            "status": emailer.status(conn),
                        }
                    )
                return

            if path == "/api/email/status":
                with get_conn() as conn:
                    self._json(emailer.status(conn))
                return

            if path == "/api/email/auth":
                self._json(emailer.auth_check())
                return

            if path == "/api/email/replies":
                with get_conn() as conn:
                    rows = conn.execute(
                        """
                        SELECT r.*, l.company
                        FROM email_replies r
                        LEFT JOIN leads l ON l.id = r.lead_id
                        ORDER BY r.created_at DESC
                        LIMIT 50
                        """
                    ).fetchall()
                    self._json({"replies": rows_to_dicts(rows)})
                return

            if path == "/api/social/status":
                with get_conn() as conn:
                    self._json(social.status(conn))
                return

            if path == "/api/social":
                query = parse_qs(urlparse(self.path).query)
                with get_conn() as conn:
                    self._json(
                        {
                            "posts": social.list_posts(
                                conn,
                                status=(query.get("status") or [""])[0],
                                platform=(query.get("platform") or [""])[0],
                                limit=int((query.get("limit") or ["100"])[0]),
                            ),
                            "status": social.status(conn),
                        }
                    )
                return

            if path == "/api/activity":
                with get_conn() as conn:
                    self._json({"activity": manager.recent_activity(conn, 40)})
                return

            if path == "/u/health-check":
                self._send(b"ok", "text/plain; charset=utf-8")
                return

            poster = POSTER_RE.match(path)
            if poster:
                self._serve_static("/static/assets/" + poster.group(1))
                return

            unsub = UNSUBSCRIBE_RE.match(path)
            if unsub:
                with get_conn() as conn:
                    target = emailer.unsubscribe_target(conn, unsub.group(1))
                if target is None:
                    self._send(
                        self._unsubscribe_page(None, invalid=True).encode("utf-8"),
                        "text/html; charset=utf-8",
                        404,
                    )
                else:
                    self._send(
                        self._unsubscribe_page(target).encode("utf-8"),
                        "text/html; charset=utf-8",
                    )
                return

            if path.startswith("/api/"):
                self._error("Not found.", 404)
                return

            self._serve_static(path)
        except ValueError as exc:
            self._error(str(exc), 400)
        except Exception as exc:  # noqa: BLE001 - local tool, surface the message
            print(f"[error] GET {path}: {exc}", file=sys.stderr)
            self._error("Something went wrong. Check the server console.", 500)

    def do_POST(self) -> None:
        if not self._require_auth():
            return
        path = urlparse(self.path).path
        unsub = UNSUBSCRIBE_RE.match(path)
        if unsub:
            with get_conn() as conn:
                target = emailer.unsubscribe_by_token(conn, unsub.group(1))
            if target is None:
                self._send(
                    self._unsubscribe_page(None, invalid=True).encode("utf-8"),
                    "text/html; charset=utf-8",
                    404,
                )
            else:
                self._send(
                    self._unsubscribe_page(target, done=True).encode("utf-8"),
                    "text/html; charset=utf-8",
                )
            return

        try:
            payload = self._read_json()

            if path == "/api/plan/run":
                with get_conn() as conn:
                    result = manager.generate_daily_plan(conn, self._day())
                    self._json({"result": result, "overview": manager.overview(conn, self._day())})
                return

            if path == "/api/digest/run":
                with get_conn() as conn:
                    report = manager.daily_digest(conn, self._day())
                    self._json({"report": report})
                return

            if path == "/api/drafts/generate":
                limit = int(payload.get("limit", 20))
                with get_conn() as conn:
                    result = emailer.generate_drafts(conn, limit)
                    self._json(
                        {
                            "result": result,
                            "drafts": emailer.list_drafts(conn),
                            "status": emailer.status(conn),
                        }
                    )
                return

            if path == "/api/drafts/send":
                limit = payload.get("limit")
                with get_conn() as conn:
                    result = emailer.send_approved(
                        conn, int(limit) if limit is not None else None
                    )
                    self._json(
                        {
                            "result": result,
                            "drafts": emailer.list_drafts(conn),
                            "status": emailer.status(conn),
                        }
                    )
                return

            if path == "/api/email/check-replies":
                with get_conn() as conn:
                    result = emailer.check_replies(conn)
                    self._json(
                        {
                            "result": result,
                            "drafts": emailer.list_drafts(conn),
                            "status": emailer.status(conn),
                        }
                    )
                return

            if path == "/api/email/pause":
                paused = bool(payload.get("paused"))
                with get_conn() as conn:
                    self._json({"status": emailer.set_paused(conn, paused)})
                return

            if path == "/api/social/generate":
                with get_conn() as conn:
                    result = social.generate_daily_posts(
                        conn,
                        day=str(payload.get("day") or "") or None,
                        replace_open=bool(payload.get("replace_open")),
                        campaign=str(payload.get("campaign") or "") or None,
                    )
                    self._json({"result": result, "status": social.status(conn)})
                return

            if path == "/api/social":
                with get_conn() as conn:
                    post = social.create_post(conn, payload)
                    self._json({"post": post, "status": social.status(conn)}, 201)
                return

            if path == "/api/tasks":
                title = str(payload.get("title", "")).strip()
                if not title:
                    self._error("Task title is required.")
                    return
                if len(title) > 200:
                    self._error("Task title is too long (max 200 characters).")
                    return
                category = str(payload.get("category", "admin"))
                if category not in TASK_CATEGORIES:
                    self._error("Unknown task category.")
                    return
                try:
                    priority = int(payload.get("priority", 2))
                except (TypeError, ValueError):
                    priority = 2
                priority = min(max(priority, 1), 3)
                due_date = payload.get("due_date") or manager.today_str()
                if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(due_date)):
                    self._error("due_date must be YYYY-MM-DD.")
                    return
                with get_conn() as conn:
                    manager.add_task(
                        conn,
                        title=title,
                        category=category,
                        detail=str(payload.get("detail", "")).strip(),
                        priority=priority,
                        due_date=due_date,
                    )
                    row = conn.execute(
                        "SELECT * FROM tasks ORDER BY id DESC LIMIT 1"
                    ).fetchone()
                    self._json({"task": row_to_dict(row)}, 201)
                return

            if path == "/api/leads/import/preview":
                csv_text = str(payload.get("csv_text", ""))
                with get_conn() as conn:
                    self._json(leads.build_preview(conn, csv_text))
                return

            if path == "/api/leads/import":
                csv_text = str(payload.get("csv_text", ""))
                source = str(payload.get("source", "")).strip() or "CSV import"
                filename = str(payload.get("filename", "")).strip() or None
                with get_conn() as conn:
                    result = leads.import_csv(conn, csv_text, source=source, filename=filename)
                    self._json({"result": result, "stats": leads.lead_stats(conn)}, 201)
                return

            if path == "/api/leads/verify":
                limit = int(payload.get("limit", 25))
                with get_conn() as conn:
                    self._json(leads.bulk_verify(conn, limit))
                return

            if path == "/api/leads/enrich":
                limit = int(payload.get("limit", 3))
                with get_conn() as conn:
                    self._json(leads.bulk_enrich(conn, limit))
                return

            verify_match = LEAD_VERIFY_RE.match(path)
            if verify_match:
                with get_conn() as conn:
                    result = leads.verify_lead(conn, int(verify_match.group(1)))
                if not result.get("ok"):
                    self._error(result.get("error", "Lead not found"), 404)
                    return
                self._json(result)
                return

            enrich_match = LEAD_ENRICH_RE.match(path)
            if enrich_match:
                with get_conn() as conn:
                    result = leads.enrich_lead(conn, int(enrich_match.group(1)))
                if not result.get("ok") and result.get("error") == "Lead not found":
                    self._error("Lead not found", 404)
                    return
                self._json(result)
                return

            if path == "/api/leads":
                with get_conn() as conn:
                    lead, created, reason = leads.create_lead(conn, payload, source="manual")
                if not created:
                    status = 409 if "exists" in (reason or "").lower() else 400
                    self._error(reason or "Could not add lead.", status)
                    return
                self._json({"lead": lead}, 201)
                return

            self._error("Not found.", 404)
        except emailer.EmailConfigError as exc:
            self._error(str(exc), 409)
        except ValueError as exc:
            self._error(str(exc), 400)
        except Exception as exc:  # noqa: BLE001
            print(f"[error] POST {path}: {exc}", file=sys.stderr)
            self._error("Something went wrong. Check the server console.", 500)

    def do_PATCH(self) -> None:
        if not self._require_auth():
            return
        path = urlparse(self.path).path
        task_match = TASK_ID_RE.match(path)
        lead_match = LEAD_ID_RE.match(path)
        draft_match = DRAFT_ID_RE.match(path)
        post_match = POST_ID_RE.match(path)
        try:
            if task_match:
                payload = self._read_json()
                status = str(payload.get("status", "done"))
                with get_conn() as conn:
                    task = manager.set_task_status(conn, int(task_match.group(1)), status)
                    if task is None:
                        self._error("Task not found.", 404)
                        return
                    self._json({"task": task})
                return

            if lead_match:
                payload = self._read_json()
                with get_conn() as conn:
                    lead, reason = leads.update_lead(conn, int(lead_match.group(1)), payload)
                    if lead is None:
                        status = 404 if "not found" in (reason or "").lower() else 400
                        self._error(reason or "Could not update lead.", status)
                        return
                    self._json({"lead": lead, "stats": leads.lead_stats(conn)})
                return

            if draft_match:
                payload = self._read_json()
                action = str(payload.get("action", "")).strip().lower()
                with get_conn() as conn:
                    if action in {"approve", "unapprove", "cancel"}:
                        status_map = {"approve": "approved", "unapprove": "draft", "cancel": "canceled"}
                        draft, reason = emailer.update_draft(conn, int(draft_match.group(1)), {"status": status_map[action]})
                    else:
                        draft, reason = emailer.update_draft(conn, int(draft_match.group(1)), payload)
                    if draft is None:
                        status = 404 if "not found" in str(reason).lower() else 400
                        self._error(reason or "Could not update draft.", status)
                        return
                    self._json({"draft": draft, "status": emailer.status(conn)})
                return

            if post_match:
                payload = self._read_json()
                action = str(payload.get("action", "")).strip().lower()
                with get_conn() as conn:
                    try:
                        if action in {"approve", "schedule", "post", "cancel", "draft"}:
                            status_map = {"approve": "approved", "schedule": "scheduled", "post": "posted", "cancel": "canceled", "draft": "draft"}
                            post = social.mark_post(conn, int(post_match.group(1)), status_map[action])
                        else:
                            post = social.update_post(conn, int(post_match.group(1)), payload)
                    except ValueError as exc:
                        self._error(str(exc), 404 if "not found" in str(exc).lower() else 400)
                        return
                    self._json({"post": post, "status": social.status(conn)})
                return

            self._error("Not found.", 404)
        except ValueError as exc:
            self._error(str(exc), 400)
        except Exception as exc:  # noqa: BLE001
            print(f"[error] PATCH {path}: {exc}", file=sys.stderr)
            self._error("Something went wrong. Check the server console.", 500)

    def do_DELETE(self) -> None:
        if not self._require_auth():
            return
        path = urlparse(self.path).path
        task_match = TASK_ID_RE.match(path)
        lead_match = LEAD_ID_RE.match(path)
        draft_match = DRAFT_ID_RE.match(path)
        post_match = POST_ID_RE.match(path)
        try:
            if task_match:
                with get_conn() as conn:
                    if not manager.delete_task(conn, int(task_match.group(1))):
                        self._error("Task not found.", 404)
                        return
                    self._json({"ok": True})
                return

            if lead_match:
                with get_conn() as conn:
                    if not leads.delete_lead(conn, int(lead_match.group(1))):
                        self._error("Lead not found.", 404)
                        return
                    self._json({"ok": True, "stats": leads.lead_stats(conn)})
                return

            if draft_match:
                with get_conn() as conn:
                    if not emailer.delete_draft(conn, int(draft_match.group(1))):
                        self._error("Draft not found or currently sending.", 404)
                        return
                    self._json({"ok": True, "status": emailer.status(conn)})
                return

            if post_match:
                with get_conn() as conn:
                    if not social.delete_post(conn, int(post_match.group(1))):
                        self._error("Post not found.", 404)
                        return
                    self._json({"ok": True, "status": social.status(conn)})
                return

            self._error("Not found.", 404)
        except Exception as exc:  # noqa: BLE001
            print(f"[error] DELETE {path}: {exc}", file=sys.stderr)
            self._error("Something went wrong. Check the server console.", 500)

    # ---------- static files ----------

    def _serve_static(self, path: str) -> None:
        if path in ("/", ""):
            name = "index.html"
        elif path == "/favicon.ico":
            self._send(b"", "image/x-icon", 204)
            return
        elif path.startswith("/static/"):
            name = path[len("/static/") :]
        else:
            self._error("Not found.", 404)
            return

        static_root = STATIC_DIR.resolve()
        file_path = (static_root / name).resolve()
        if static_root not in file_path.parents:
            self._error("Forbidden.", 403)
            return
        if not file_path.is_file():
            self._error("Not found.", 404)
            return

        content_type = mimetypes.guess_type(str(file_path))[0] or "application/octet-stream"
        if content_type.startswith("text/") or content_type in (
            "application/javascript",
            "application/json",
        ):
            content_type += "; charset=utf-8"
        self._send(file_path.read_bytes(), content_type)


# ---------- CLI ----------


def cmd_serve(args: argparse.Namespace) -> None:
    path = bootstrap()
    scheduler = DailyScheduler()
    scheduler.start()
    try:
        server = ThreadingHTTPServer((args.host, args.port), SalesOSHandler)
    except OSError as exc:
        scheduler.stop()
        print(f"Could not start on {args.host}:{args.port} — {exc}", file=sys.stderr)
        print("Try a different port: python app.py serve --port 8788", file=sys.stderr)
        raise SystemExit(1)

    print("")
    print(f"  {BUSINESS['name']} — Sales OS")
    print(f"  Dashboard   http://{args.host}:{args.port}")
    print(f"  Database    {path}")
    print("  Scheduler   daily plan + 18:00 digest running in the background")
    print("  Press Ctrl+C to stop.")
    print("")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopping…")
    finally:
        scheduler.stop()
        server.server_close()


def cmd_initdb(args: argparse.Namespace) -> None:
    path = bootstrap()
    print(f"Database ready: {path}")
    if args.demo:
        from seed import seed_demo

        seed_demo(force=args.force)


def cmd_plan(args: argparse.Namespace) -> None:
    bootstrap()
    with get_conn() as conn:
        result = manager.generate_daily_plan(conn, args.date)
        print(f"Plan for {manager.human_date(result['day'])}: {result['created']} new task(s).")
        for task in result["tasks"]:
            mark = "✓" if task["status"] == "done" else "•"
            print(f"  {mark} [{task['category_label']}] {task['title']}")


def cmd_digest(args: argparse.Namespace) -> None:
    bootstrap()
    with get_conn() as conn:
        report = manager.daily_digest(conn, args.date)
    print(report["summary"])
    for line in report["highlights"]:
        print(f"  - {line}")


def cmd_status(args: argparse.Namespace) -> None:
    bootstrap()
    with get_conn() as conn:
        data = manager.overview(conn, args.date)
    m = data["metrics"]
    scout = data["scout"]
    print(f"{BUSINESS['name']} — {data['date_label']}")
    print(data["briefing"])
    print(
        f"Leads {m['leads_total']} · new {m['new_leads']} · replies+ {m['replies']} · "
        f"drafts {m['drafts_pending']} ({m['drafts_approved']} approved) · "
        f"follow-ups {m['followups_due']}"
    )
    print(
        f"Scout: {scout['tier_a']} tier A · {scout['missing_email']} need email · "
        f"{scout['unverified']} unverified · {scout['valid']} valid"
    )
    print(f"Tasks {m['tasks_done']}/{m['tasks_total']} done")
    for task in data["tasks"]:
        mark = "✓" if task["status"] == "done" else "•"
        print(f"  {mark} {task['title']}")


def cmd_rescore(args: argparse.Namespace) -> None:
    bootstrap()
    with get_conn() as conn:
        count = leads.rescore_all(conn)
    print(f"Rescored {count} lead(s) against the current ICP.")


def cmd_drafts(args: argparse.Namespace) -> None:
    bootstrap()
    with get_conn() as conn:
        result = emailer.generate_drafts(conn, args.limit)
        status = emailer.status(conn)
    print(f"Created {result['created']} draft(s); {result['skipped']} lead(s) skipped.")
    print(f"Queue: {status['counts']['draft']} to review · {status['counts']['approved']} approved.")
    for draft in result["drafts"]:
        print(f"  #{draft['id']} {draft['company']} — step {draft['step']} → {draft['email']}")


def cmd_send(args: argparse.Namespace) -> None:
    bootstrap()
    with get_conn() as conn:
        status = emailer.status(conn)
        approved = status["counts"]["approved"]
        if not args.yes:
            print(
                f"{approved} approved email(s) · {status['remaining']} send(s) left today "
                f"(cap {status['cap']})."
            )
            print("Nothing sent. Add --yes to release the approved queue.")
            return
        try:
            result = emailer.send_approved(conn, args.limit)
        except emailer.EmailConfigError as exc:
            print(f"Cannot send: {exc}", file=sys.stderr)
            raise SystemExit(1) from exc
        status = emailer.status(conn)
    print(
        f"Sent {result['sent']} · failed {result['failed']} · skipped {result['skipped']} "
        f"· remaining today {status['remaining']}."
    )
    if result.get("error"):
        print(f"Last error: {result['error']}", file=sys.stderr)


def cmd_replies(args: argparse.Namespace) -> None:
    bootstrap()
    with get_conn() as conn:
        try:
            result = emailer.check_replies(conn, args.days)
        except emailer.EmailConfigError as exc:
            print(f"Cannot check replies: {exc}", file=sys.stderr)
            raise SystemExit(1) from exc
    print(
        f"Checked {result['checked']} new message(s); matched {result['matched']} "
        f"to leads over the last {result['days']} day(s) "
        f"via {str(result.get('mode') or 'inbox').upper()}."
    )


def cmd_email_status(args: argparse.Namespace) -> None:
    bootstrap()
    with get_conn() as conn:
        status = emailer.status(conn)
    counts = status["counts"]
    print(
        f"Email Agent — {'configured' if status['configured'] else 'setup needed'} · "
        f"{'paused' if status['paused'] else 'active'}"
    )
    print(
        f"Queue: {counts['draft']} draft · {counts['approved']} approved · "
        f"{counts['sent_today']} sent today · {counts['failed']} failed"
    )
    print(
        f"Cap {status['cap']} · remaining {status['remaining']} · "
        f"from {status['from_email']} · inbox "
        f"{str(status['inbox_mode'] or 'not configured').upper()}"
    )
    if status.get("local_capture"):
        print("Local test relay: messages are captured, not delivered to the internet.")
    if status["missing"]:
        print("Missing sending settings: " + ", ".join(status["missing"]))
    if args.auth:
        auth = emailer.auth_check()
        print(
            f"DNS auth for {auth['domain']}: SPF {'ok' if auth['spf_ok'] else 'missing'} · "
            f"DKIM {'ok' if auth['dkim_ok'] else 'missing'} · "
            f"DMARC {'ok' if auth['dmarc_ok'] else 'missing'}"
        )


def cmd_email_test(args: argparse.Namespace) -> None:
    result = emailer.test_mailbox(args.to)
    print(f"Mailbox test — {result['to']}")
    print(f"SMTP login: {'ok' if result['smtp_login'] else 'failed'}")
    print(f"Test email sent: {'yes' if result['sent'] else 'no'}")
    if result["inbox_mode"]:
        print(
            f"Inbox ({result['inbox_mode'].upper()}) login: "
            f"{'ok' if result['inbox_login'] else 'failed'} · "
            f"{result['found']} test message(s) visible"
        )
    else:
        print("Inbox: not configured (replies cannot be detected)")
    for error in result["errors"]:
        print(f"  ! {error}")
    if result["sent"] and result["inbox_login"]:
        print("Result: SMTP and inbox are both working.")
    else:
        print("Result: not ready — fix the errors above and run it again.")


def cmd_social_generate(args: argparse.Namespace) -> None:
    bootstrap()
    with get_conn() as conn:
        result = social.generate_daily_posts(conn, day=args.date, replace_open=args.replace, campaign=args.campaign)
        status = social.status(conn)
    print(f"Created {result['created']} post(s) for {result['day']} ({result['skipped']} already existed). Campaign: {result.get('campaign')}")
    for post in result["posts"]:
        print(f"  #{post['id']} {post['platform']} · {post['status']}")
    print(f"Queue: {status['counts']['draft']} draft · {status['counts']['approved']} approved · {status['counts']['posted']} posted")


def cmd_social_status(args: argparse.Namespace) -> None:
    bootstrap()
    with get_conn() as conn:
        data = social.status(conn)
        posts = social.list_posts(conn, limit=10)
    counts = data["counts"]
    print(f"Social Agent — {data['posting_mode']} publishing")
    print(f"Queue: {counts['draft']} draft · {counts['approved']} approved · {counts['scheduled']} scheduled · {counts['posted']} posted")
    print(f"Poster: {data['poster_name']}  |  Handle: {data['brand_handle']}")
    for post in posts[:5]:
        print(f"  #{post['id']} {post['platform']} · {post['status']} · {post.get('scheduled_for') or ''}")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="app.py",
        description="SalesTC Sales OS — local sales agent dashboard.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    serve = sub.add_parser("serve", help="run the dashboard and scheduler")
    serve.add_argument("--host", default=os.environ.get("SALES_HOST", "127.0.0.1"))
    serve.add_argument("--port", type=int, default=int(os.environ.get("PORT") or os.environ.get("SALES_PORT", "8787")))
    serve.set_defaults(func=cmd_serve)

    init = sub.add_parser("initdb", help="create the SQLite database")
    init.add_argument("--demo", action="store_true", help="load the demo pipeline")
    init.add_argument("--force", action="store_true", help="replace existing data in demo mode")
    init.set_defaults(func=cmd_initdb)

    plan = sub.add_parser("plan", help="generate today's task list")
    plan.add_argument("--date", default=None, help="YYYY-MM-DD (default: today)")
    plan.set_defaults(func=cmd_plan)

    digest = sub.add_parser("digest", help="write the end-of-day report")
    digest.add_argument("--date", default=None, help="YYYY-MM-DD (default: today)")
    digest.set_defaults(func=cmd_digest)

    status = sub.add_parser("status", help="print a quick summary")
    status.add_argument("--date", default=None, help="YYYY-MM-DD (default: today)")
    status.set_defaults(func=cmd_status)

    rescore = sub.add_parser("rescore", help="re-score every lead against the ICP")
    rescore.set_defaults(func=cmd_rescore)

    drafts = sub.add_parser("drafts", help="generate outreach drafts for eligible leads")
    drafts.add_argument("--limit", type=int, default=10)
    drafts.set_defaults(func=cmd_drafts)

    send = sub.add_parser("send", help="send approved email drafts")
    send.add_argument("--limit", type=int, default=None)
    send.add_argument("--yes", action="store_true", help="actually send")
    send.set_defaults(func=cmd_send)

    replies = sub.add_parser("replies", help="check the inbox (IMAP or POP3) for new replies")
    replies.add_argument("--days", type=int, default=None)
    replies.set_defaults(func=cmd_replies)

    email_status = sub.add_parser("email-status", help="show the email queue and setup")
    email_status.add_argument("--auth", action="store_true", help="also check SPF/DKIM/DMARC")
    email_status.set_defaults(func=cmd_email_status)

    email_test = sub.add_parser(
        "email-test", help="send one test email, then check the inbox login"
    )
    email_test.add_argument(
        "--to", default=None, help="recipient (defaults to SMTP_USER, i.e. your own inbox)"
    )
    email_test.set_defaults(func=cmd_email_test)

    social_gen = sub.add_parser("social-generate", help="generate daily social drafts for review")
    social_gen.add_argument("--date", default=None)
    social_gen.add_argument("--replace", action="store_true", help="replace open drafts for that day")
    social_gen.add_argument("--campaign", default=None, help="campaign key, e.g. usa-vehicles-nigeria")
    social_gen.set_defaults(func=cmd_social_generate)

    social_status = sub.add_parser("social-status", help="show social post queue")
    social_status.set_defaults(func=cmd_social_status)

    return parser


def main() -> None:
    load_env()
    parser = build_parser()
    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
