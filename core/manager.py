"""The Sales Manager agent.

Plans each day from what is actually in the pipeline, creates deduplicated
tasks, writes the daily briefing and produces the end-of-day digest.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import date, datetime, timedelta

from core.activity import log_activity
from core.config import (
    AGENTS,
    BUSINESS,
    DAILY_TARGETS,
    PIPELINE_STAGES,
    TASK_CATEGORIES,
)
from core.db import get_setting, now_iso, row_to_dict, rows_to_dicts
from core.leads import lead_stats

FOLLOWUP_CAP = 10


def today_str(day: date | None = None) -> str:
    return (day or date.today()).isoformat()


def human_date(day: str) -> str:
    return datetime.strptime(day, "%Y-%m-%d").strftime("%a %d %b %Y")


def pipeline_counts(conn: sqlite3.Connection) -> list[dict]:
    rows = conn.execute(
        "SELECT status, COUNT(*) AS count FROM leads GROUP BY status"
    ).fetchall()
    counts = {row["status"]: row["count"] for row in rows}
    return [
        {"status": stage, "count": int(counts.get(stage, 0))}
        for stage in PIPELINE_STAGES
    ]


def metrics(conn: sqlite3.Connection, day: str | None = None) -> dict:
    day = day or today_str()
    week_ago = (date.today() - timedelta(days=7)).isoformat() + "T00:00:00"

    def scalar(sql: str, params: tuple = ()) -> int:
        row = conn.execute(sql, params).fetchone()
        return int(row[0]) if row else 0

    new_leads = scalar("SELECT COUNT(*) FROM leads WHERE status = 'new'")
    drafts_pending = scalar("SELECT COUNT(*) FROM email_drafts WHERE status = 'draft'")
    drafts_approved = scalar("SELECT COUNT(*) FROM email_drafts WHERE status = 'approved'")
    social_drafts = scalar("SELECT COUNT(*) FROM social_posts WHERE status IN ('draft','approved')")
    followups_due = scalar(
        """
        SELECT COUNT(*) FROM leads
        WHERE status IN ('contacted', 'replied', 'qualified', 'quoted')
          AND next_followup_date IS NOT NULL
          AND next_followup_date <= ?
        """,
        (day,),
    )
    tasks_total = scalar("SELECT COUNT(*) FROM tasks WHERE due_date = ?", (day,))
    tasks_done = scalar(
        "SELECT COUNT(*) FROM tasks WHERE due_date = ? AND status = 'done'", (day,)
    )
    emails_sent_7d = scalar(
        "SELECT COUNT(*) FROM email_drafts WHERE status = 'sent' AND sent_at >= ?",
        (week_ago,),
    )
    replies = scalar(
        "SELECT COUNT(*) FROM leads WHERE status IN ('replied', 'qualified', 'quoted', 'won')"
    )
    leads_total = scalar("SELECT COUNT(*) FROM leads")
    scout = lead_stats(conn)

    return {
        "new_leads": new_leads,
        "drafts_pending": drafts_pending,
        "drafts_approved": drafts_approved,
        "social_drafts": social_drafts,
        "followups_due": followups_due,
        "tasks_total": tasks_total,
        "tasks_done": tasks_done,
        "tasks_open": max(tasks_total - tasks_done, 0),
        "emails_sent_7d": emails_sent_7d,
        "replies": replies,
        "leads_total": leads_total,
        "leads_missing_email": scout["missing_email"],
        "emails_unverified": scout["unverified"],
        "tier_a_leads": scout["tier_a"],
        "invalid_emails": scout["invalid"],
    }


def add_task(
    conn: sqlite3.Connection,
    *,
    title: str,
    category: str = "admin",
    detail: str = "",
    priority: int = 2,
    due_date: str | None = None,
    dedupe_key: str | None = None,
    related_type: str | None = None,
    related_id: int | None = None,
) -> bool:
    """Insert a task. Returns True when a new row was created."""
    if category not in TASK_CATEGORIES:
        category = "admin"
    agent = TASK_CATEGORIES[category]["agent"]
    cursor = conn.execute(
        """
        INSERT OR IGNORE INTO tasks
            (dedupe_key, title, detail, category, agent, priority, due_date,
             status, related_type, related_id, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, 'open', ?, ?, ?)
        """,
        (
            dedupe_key,
            title.strip(),
            detail.strip(),
            category,
            agent,
            int(priority),
            due_date or today_str(),
            related_type,
            related_id,
            now_iso(),
        ),
    )
    created = cursor.rowcount == 1
    if created:
        log_activity(
            conn,
            agent,
            "task_created",
            title.strip(),
            {"category": category, "priority": int(priority)},
        )
    return created


def set_task_status(conn: sqlite3.Connection, task_id: int, status: str) -> dict | None:
    if status not in {"open", "done", "skipped"}:
        raise ValueError("status must be open, done or skipped")
    completed_at = now_iso() if status == "done" else None
    conn.execute(
        "UPDATE tasks SET status = ?, completed_at = ? WHERE id = ?",
        (status, completed_at, task_id),
    )
    row = conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
    if row is None:
        return None
    if status == "done":
        log_activity(conn, "manager", "task_done", row["title"])
    elif status == "open":
        log_activity(conn, "manager", "task_reopened", row["title"])
    return row_to_dict(row)


def delete_task(conn: sqlite3.Connection, task_id: int) -> bool:
    row = conn.execute("SELECT title FROM tasks WHERE id = ?", (task_id,)).fetchone()
    if row is None:
        return False
    conn.execute("DELETE FROM tasks WHERE id = ?", (task_id,))
    log_activity(conn, "manager", "task_deleted", row["title"])
    return True


def list_tasks(conn: sqlite3.Connection, day: str | None = None) -> list[dict]:
    day = day or today_str()
    rows = conn.execute(
        """
        SELECT * FROM tasks
        WHERE due_date = ?
        ORDER BY CASE status WHEN 'open' THEN 0 WHEN 'done' THEN 1 ELSE 2 END,
                 priority ASC, id ASC
        """,
        (day,),
    ).fetchall()
    tasks = rows_to_dicts(rows)
    for task in tasks:
        category = TASK_CATEGORIES.get(task["category"], TASK_CATEGORIES["admin"])
        task["category_label"] = category["label"]
    return tasks


def _due_followups(conn: sqlite3.Connection, day: str, limit: int = FOLLOWUP_CAP) -> list[dict]:
    rows = conn.execute(
        """
        SELECT * FROM leads
        WHERE status IN ('contacted', 'replied', 'qualified', 'quoted')
          AND next_followup_date IS NOT NULL
          AND next_followup_date <= ?
        ORDER BY next_followup_date ASC, id ASC
        """,
        (day,),
    ).fetchall()
    return rows_to_dicts(rows[:limit])


def generate_daily_plan(
    conn: sqlite3.Connection, day: str | None = None
) -> dict:
    """Build today's task list from leads, drafts, social posts and follow-ups."""
    day = day or today_str()
    created = 0
    target = int(get_setting(conn, "daily_lead_target", DAILY_TARGETS["new_leads"]) or 10)

    new_leads = rows_to_dicts(
        conn.execute(
            "SELECT * FROM leads WHERE status = 'new' ORDER BY created_at DESC"
        ).fetchall()
    )
    if new_leads:
        names = ", ".join(lead["company"] for lead in new_leads[:4])
        detail = f"New leads: {names}."
        if len(new_leads) > 4:
            detail += f" +{len(new_leads) - 4} more."
        detail += " Review each one and queue a first outreach email."
        created += add_task(
            conn,
            title=f"Work {len(new_leads)} new lead{'s' if len(new_leads) != 1 else ''}",
            category="outreach",
            detail=detail,
            priority=2,
            due_date=day,
            dedupe_key=f"plan:{day}:review-leads",
        )
    else:
        created += add_task(
            conn,
            title=f"Source {target} new importer/exporter leads",
            category="lead_research",
            detail=(
                "No unworked leads left. Find companies that ship vehicles, "
                "machinery or project cargo and verify a named contact."
            ),
            priority=2,
            due_date=day,
            dedupe_key=f"plan:{day}:source-leads",
        )

    drafts = conn.execute(
        "SELECT COUNT(*) AS count FROM email_drafts WHERE status = 'draft'"
    ).fetchone()["count"]
    if drafts:
        created += add_task(
            conn,
            title=f"Approve {drafts} email draft{'s' if drafts != 1 else ''}",
            category="outreach",
            detail="Open the approval queue, edit if needed, then release them.",
            priority=1,
            due_date=day,
            dedupe_key=f"plan:{day}:approve-drafts",
        )

    ready_to_draft = conn.execute(
        """
        SELECT COUNT(*) AS count FROM leads l
        WHERE l.email IS NOT NULL AND l.email <> ''
          AND l.status IN ('new', 'contacted')
          AND l.email_status NOT IN ('invalid', 'risky', 'suppressed', 'missing')
          AND NOT EXISTS (
              SELECT 1 FROM email_drafts d
              WHERE d.lead_id = l.id AND d.status IN ('draft', 'approved', 'sending')
          )
          AND NOT EXISTS (
              SELECT 1 FROM suppression s WHERE s.email = lower(l.email)
          )
        """
    ).fetchone()["count"]
    if ready_to_draft:
        created += add_task(
            conn,
            title=f"Prepare outreach drafts for {ready_to_draft} lead{'s' if ready_to_draft != 1 else ''}",
            category="outreach",
            detail=(
                "Open the Email tab and generate drafts, or write a first touch "
                "yourself. Everything waits for approval before it sends."
            ),
            priority=2,
            due_date=day,
            dedupe_key=f"plan:{day}:generate-drafts",
        )

    followups = _due_followups(conn, day)
    for lead in followups:
        contact = lead.get("contact_name") or "the contact"
        channel = lead.get("email") or lead.get("phone") or "email"
        created += add_task(
            conn,
            title=f"Follow up with {lead['company']}",
            category="follow_up",
            detail=f"Contact: {contact} · {channel} · Stage: {lead['status']}",
            priority=1,
            due_date=day,
            dedupe_key=f"followup:{lead['id']}:{day}",
            related_type="lead",
            related_id=lead["id"],
        )

    scout = lead_stats(conn)
    if scout["unverified"]:
        created += add_task(
            conn,
            title=f"Verify {scout['unverified']} lead email{'s' if scout['unverified'] != 1 else ''}",
            category="lead_research",
            detail=(
                "Run email verification from the lead pipeline. Valid addresses "
                "protect the sending domain; unknowns can wait for a retry."
            ),
            priority=2,
            due_date=day,
            dedupe_key=f"plan:{day}:verify-emails",
        )
    if scout["missing_email"]:
        created += add_task(
            conn,
            title=f"Find emails for {scout['missing_email']} lead{'s' if scout['missing_email'] != 1 else ''}",
            category="lead_research",
            detail=(
                "Check the company website's public contact pages, or add a named "
                "contact from a trade directory. No scraping behind logins."
            ),
            priority=2,
            due_date=day,
            dedupe_key=f"plan:{day}:find-emails",
        )

    social_drafts = conn.execute(
        """
        SELECT COUNT(*) AS count FROM social_posts
        WHERE status = 'draft'
          AND (scheduled_for IS NULL OR scheduled_for <= ?)
        """,
        (day,),
    ).fetchone()["count"]
    if social_drafts:
        created += add_task(
            conn,
            title=f"Review {social_drafts} social post{'s' if social_drafts != 1 else ''}",
            category="social",
            detail="Check the copy, add a cargo photo or route graphic, then schedule.",
            priority=2,
            due_date=day,
            dedupe_key=f"plan:{day}:social",
        )
    else:
        created += add_task(
            conn,
            title="Create today's social post",
            category="social",
            detail="One useful post beats three salesy ones: a route update, cargo tip or shipment story.",
            priority=2,
            due_date=day,
            dedupe_key=f"plan:{day}:social",
        )

    created += add_task(
        conn,
        title="Check email and WhatsApp for quote requests",
        category="quote",
        detail="Reply within one business day. Log every enquiry as a lead with the route and cargo.",
        priority=2,
        due_date=day,
        dedupe_key=f"plan:{day}:inbox",
    )

    created += add_task(
        conn,
        title="Log outreach and review today's numbers",
        category="admin",
        detail="Mark tasks done, update lead stages, then run the daily digest.",
        priority=3,
        due_date=day,
        dedupe_key=f"plan:{day}:eod",
    )

    if created:
        log_activity(
            conn,
            "manager",
            "daily_plan",
            f"Created {created} task{'s' if created != 1 else ''} for {human_date(day)}",
            {"day": day, "created": created},
        )
    return {"day": day, "created": created, "tasks": list_tasks(conn, day)}


def briefing(conn: sqlite3.Connection, day: str | None = None) -> str:
    day = day or today_str()
    m = metrics(conn, day)
    parts = []
    if m["new_leads"]:
        parts.append(f"{m['new_leads']} new lead{'s' if m['new_leads'] != 1 else ''} to work")
    if m["drafts_pending"]:
        parts.append(f"{m['drafts_pending']} draft{'s' if m['drafts_pending'] != 1 else ''} to approve")
    if m["drafts_approved"]:
        parts.append(f"{m['drafts_approved']} approved to send")
    if m["followups_due"]:
        parts.append(f"{m['followups_due']} follow-up{'s' if m['followups_due'] != 1 else ''} due")
    if m["social_drafts"]:
        parts.append(f"{m['social_drafts']} social post{'s' if m['social_drafts'] != 1 else ''} ready")
    if m["emails_unverified"]:
        parts.append(f"{m['emails_unverified']} email{'s' if m['emails_unverified'] != 1 else ''} to verify")
    if m["leads_missing_email"]:
        parts.append(f"{m['leads_missing_email']} lead{'s' if m['leads_missing_email'] != 1 else ''} without an email")
    if not parts:
        return "Pipeline is clear. Source fresh leads and keep the social calendar full."
    return "Today: " + " · ".join(parts) + "."


def daily_digest(conn: sqlite3.Connection, day: str | None = None) -> dict:
    day = day or today_str()
    m = metrics(conn, day)
    tasks = list_tasks(conn, day)
    done = [task for task in tasks if task["status"] == "done"]
    open_tasks = [task for task in tasks if task["status"] == "open"]

    new_today = conn.execute(
        "SELECT COUNT(*) AS count FROM leads WHERE substr(created_at, 1, 10) = ?",
        (day,),
    ).fetchone()["count"]
    sent_today = conn.execute(
        "SELECT COUNT(*) AS count FROM email_drafts WHERE status = 'sent' AND substr(sent_at, 1, 10) = ?",
        (day,),
    ).fetchone()["count"]
    posts_published = conn.execute(
        "SELECT COUNT(*) AS count FROM social_posts WHERE status = 'published' AND substr(published_at, 1, 10) = ?",
        (day,),
    ).fetchone()["count"]
    tomorrow = (datetime.strptime(day, "%Y-%m-%d").date() + timedelta(days=1)).isoformat()
    followups_tomorrow = conn.execute(
        """
        SELECT COUNT(*) AS count FROM leads
        WHERE status IN ('contacted', 'replied', 'qualified', 'quoted')
          AND next_followup_date = ?
        """,
        (tomorrow,),
    ).fetchone()["count"]

    summary_lines = [
        f"SalesTC daily digest — {human_date(day)}",
        "",
        f"Tasks: {len(done)}/{len(tasks)} completed"
        + (f" · {len(open_tasks)} still open" if open_tasks else ""),
        (
            f"Pipeline: {m['leads_total']} lead{'s' if m['leads_total'] != 1 else ''} "
            f"({m['new_leads']} new, {m['replies']} replied or further)"
        ),
        (
            f"Lead quality: {m['tier_a_leads']} tier A · "
            f"{m['emails_unverified']} email(s) to verify · "
            f"{m['leads_missing_email']} without an email"
        ),
        f"Today: {new_today} lead{'s' if new_today != 1 else ''} added · "
        f"{sent_today} email{'s' if sent_today != 1 else ''} sent · "
        f"{posts_published} post{'s' if posts_published != 1 else ''} published",
    ]

    highlights = []
    if done:
        highlights.append("Completed: " + "; ".join(task["title"] for task in done[:5]))
    if open_tasks:
        highlights.append("Carried over: " + "; ".join(task["title"] for task in open_tasks[:5]))
    if m["drafts_pending"]:
        highlights.append(f"{m['drafts_pending']} email draft(s) still waiting for approval.")
    if m["drafts_approved"]:
        highlights.append(f"{m['drafts_approved']} approved email(s) ready to send.")
    if followups_tomorrow:
        highlights.append(f"{followups_tomorrow} follow-up(s) due tomorrow.")
    if not highlights:
        highlights.append("Nothing outstanding. Add tomorrow's leads and content before you close.")

    summary = "\n".join(summary_lines)
    report = {
        "date": day,
        "label": human_date(day),
        "summary": summary,
        "highlights": highlights,
        "metrics": m,
        "tasks_done": len(done),
        "tasks_total": len(tasks),
    }

    conn.execute(
        """
        INSERT INTO daily_reports (report_date, summary, metrics_json, created_at)
        VALUES (?, ?, ?, ?)
        ON CONFLICT(report_date) DO UPDATE SET
            summary = excluded.summary,
            metrics_json = excluded.metrics_json,
            created_at = excluded.created_at
        """,
        (day, summary, json.dumps(report), now_iso()),
    )
    log_activity(conn, "manager", "daily_digest", f"Digest generated for {human_date(day)}")
    return report


def latest_report(conn: sqlite3.Connection, day: str | None = None) -> dict | None:
    day = day or today_str()
    row = conn.execute(
        "SELECT * FROM daily_reports WHERE report_date = ?", (day,)
    ).fetchone()
    if row is None:
        return None
    try:
        return json.loads(row["metrics_json"])
    except (TypeError, json.JSONDecodeError):
        return {"date": day, "summary": row["summary"], "highlights": [], "metrics": {}, "label": human_date(day)}


def recent_activity(conn: sqlite3.Connection, limit: int = 12) -> list[dict]:
    rows = conn.execute(
        "SELECT * FROM activity ORDER BY id DESC LIMIT ?", (limit,)
    ).fetchall()
    return rows_to_dicts(rows)


def overview(conn: sqlite3.Connection, day: str | None = None) -> dict:
    day = day or today_str()
    tasks = list_tasks(conn, day)
    settings = {
        key: get_setting(conn, key)
        for key in ("plan_time", "digest_time", "daily_email_cap", "daily_lead_target")
    }
    return {
        "date": day,
        "date_label": human_date(day),
        "business": BUSINESS,
        "targets": DAILY_TARGETS,
        "settings": settings,
        "metrics": metrics(conn, day),
        "briefing": briefing(conn, day),
        "tasks": tasks,
        "agents": AGENTS,
        "pipeline": pipeline_counts(conn),
        "scout": lead_stats(conn),
        "activity": recent_activity(conn),
        "report": latest_report(conn, day),
    }
