#!/usr/bin/env python3
"""Load a realistic demo pipeline so you can explore the dashboard.

All demo emails use reserved example domains (they cannot receive mail) and are
marked with source="demo". Run `python app.py initdb --demo` or `python seed.py`.
"""

from __future__ import annotations

import os
import secrets
import sys
from datetime import datetime, timedelta

from core import leads as lead_scout, manager
from core.db import get_conn, init_db

DEMO_MARKER = "demo"


def _iso(days_ago: int = 0, hour: int = 9) -> str:
    moment = datetime.now() - timedelta(days=days_ago)
    return moment.replace(hour=hour, minute=15, second=0, microsecond=0).isoformat()


def _day(offset: int = 0) -> str:
    return (datetime.now().date() + timedelta(days=offset)).isoformat()


def seed_demo(force: bool = False) -> bool:
    """Insert demo leads, drafts and social posts. Returns False if skipped."""
    init_db()
    with get_conn() as conn:
        existing = conn.execute("SELECT COUNT(*) AS c FROM leads").fetchone()["c"]
        if existing and not force:
            print(f"Database already has {existing} lead(s); demo seed skipped.")
            return False

        if force:
            conn.execute("DELETE FROM email_drafts")
            conn.execute("DELETE FROM email_replies")
            conn.execute("DELETE FROM social_posts")
            conn.execute("DELETE FROM tasks")
            conn.execute("DELETE FROM activity")
            conn.execute("DELETE FROM leads")

        leads = [
            {
                "company": "Okafor Autos Ltd",
                "website": "okaforautos.example",
                "contact_name": "Chinedu Okafor",
                "role": "Procurement Lead",
                "email": "chinedu@okaforautos.example",
                "phone": "+234 803 000 0001",
                "country": "Nigeria",
                "trade_type": "importer",
                "status": "new",
                "notes": "Imports used vehicles from the USA, about 8–12 units a month.",
                "created_at": _iso(1),
                "updated_at": _iso(1),
            },
            {
                "company": "Accra Heavy Equipment",
                "website": "accraheavy.example",
                "contact_name": "Ama Mensah",
                "role": "Operations Manager",
                "email": "ama@accraheavy.example",
                "phone": "+233 20 000 0002",
                "country": "Ghana",
                "trade_type": "importer",
                "status": "contacted",
                "notes": "Imports excavators and spare parts from Dubai and Europe.",
                "created_at": _iso(6),
                "updated_at": _iso(3),
                "last_contacted_at": _iso(3),
                "next_followup_date": _day(0),
            },
            {
                "company": "Gulf Bridge Trading LLC",
                "website": "gulfbridge.example",
                "contact_name": "Rashid Al Nuaimi",
                "role": "Export Manager",
                "email": "rashid@gulfbridge.example",
                "phone": "+971 50 000 0003",
                "country": "UAE",
                "trade_type": "exporter",
                "status": "replied",
                "notes": "Exports general cargo and machinery to West Africa. Asked for a Lagos door-to-door rate.",
                "created_at": _iso(9),
                "updated_at": _iso(1),
                "last_contacted_at": _iso(1),
                "next_followup_date": _day(0),
            },
            {
                "company": "NorthStar Medical Exports",
                "website": "northstarmed.example",
                "contact_name": "Helen Brooks",
                "role": "Logistics Coordinator",
                "email": "helen@northstarmed.example",
                "phone": "+44 20 0000 0004",
                "country": "United Kingdom",
                "trade_type": "exporter",
                "status": "qualified",
                "notes": "Ships medical supplies to Nigeria quarterly. Needs temperature-aware handling.",
                "created_at": _iso(12),
                "updated_at": _iso(2),
                "last_contacted_at": _iso(2),
                "next_followup_date": _day(2),
            },
            {
                "company": "Maple Project Cargo",
                "website": "mapleproject.example",
                "contact_name": "Daniel Tremblay",
                "role": "Project Director",
                "email": "daniel@mapleproject.example",
                "phone": "+1 416 000 0005",
                "country": "Canada",
                "trade_type": "shipper",
                "status": "new",
                "notes": "Moves oversized mining equipment to Africa. Potential project cargo account.",
                "created_at": _iso(2),
                "updated_at": _iso(2),
            },
            {
                "company": "Sahel Agro Exports",
                "website": "sahelagro.example",
                "contact_name": "Fatima Bello",
                "role": "Export Desk",
                "email": "fatima@sahelagro.example",
                "phone": "+234 805 000 0006",
                "country": "Nigeria",
                "trade_type": "exporter",
                "status": "new",
                "notes": "Exports sesame and agricultural goods to Europe and Dubai.",
                "created_at": _iso(4),
                "updated_at": _iso(4),
            },
            {
                "company": "RheinCargo GmbH",
                "website": "rheincargo.example",
                "contact_name": "Lukas Weber",
                "role": "Procurement",
                "email": "lukas@rheincargo.example",
                "phone": "+49 221 000 0007",
                "country": "Germany",
                "trade_type": "importer",
                "status": "contacted",
                "notes": "Imports industrial machinery spares; interested in consolidated sea freight.",
                "created_at": _iso(8),
                "updated_at": _iso(4),
                "last_contacted_at": _iso(4),
                "next_followup_date": _day(2),
            },
            {
                "company": "Pacific Auto Imports",
                "website": "pacificauto.example",
                "contact_name": "Olivia Chen",
                "role": "Director",
                "email": "olivia@pacificauto.example",
                "phone": "+61 2 0000 0008",
                "country": "Australia",
                "trade_type": "importer",
                "status": "new",
                "notes": "Imports Japanese and European vehicles into Australia.",
                "created_at": _iso(5),
                "updated_at": _iso(5),
            },
            {
                "company": "Lagos Builders Depot",
                "website": "lagosbuilders.example",
                "contact_name": None,
                "role": None,
                "email": None,
                "phone": None,
                "country": "Nigeria",
                "trade_type": "importer",
                "status": "new",
                "notes": "Imports tiles, cement and building materials from Turkey and China. Website has a sales office but no email in the directory listing.",
                "created_at": _iso(3),
                "updated_at": _iso(3),
            },
        ]

        for lead in leads:
            columns = ", ".join(lead.keys())
            placeholders = ", ".join("?" for _ in lead)
            conn.execute(
                f"INSERT OR IGNORE INTO leads ({columns}) VALUES ({placeholders})",
                tuple(lead.values()),
            )

        lead_rows = {
            row["company"]: row
            for row in conn.execute("SELECT * FROM leads").fetchall()
        }

        def demo_footer(token: str) -> str:
            # The demo dashboard runs locally, so the live unsubscribe route is local too.
            base = (os.environ.get("PUBLIC_BASE_URL") or "http://127.0.0.1:8787").rstrip("/")
            address = (os.environ.get("MAILING_ADDRESS") or "").strip()
            lines = ["", ""]
            if address:
                lines.append(address)
            lines.append(f"Not relevant? Unsubscribe: {base}/u/{token}")
            lines.append('Or reply "unsubscribe" and we will remove you.')
            return "\n".join(lines)

        accra_token = secrets.token_urlsafe(18)
        gulf_token = secrets.token_urlsafe(18)
        drafts = [
            {
                "lead_id": lead_rows["Accra Heavy Equipment"]["id"],
                "to_email": lead_rows["Accra Heavy Equipment"]["email"],
                "subject": "Door-to-door Dubai → Accra for your excavators",
                "body": (
                    "Hi Ama,\n\n"
                    "I saw that Accra Heavy Equipment imports excavators and spare parts from Dubai and Europe. "
                    "We run sea and air freight from Dubai into Accra with pickup, clearance coordination and delivery to your yard.\n\n"
                    "If you send me the next shipment's size and ready date, I'll come back with a door-to-door rate and transit time. "
                    "No obligation.\n\n"
                    "Would a quick call this week help?\n\n"
                    "Chinedu\nsalesatintlogistics\nSalesTC Intl Logistics\n+234 707 089 4468"
                ),
                "sequence_step": 2,
                "template": "follow_up",
                "status": "draft",
                "scheduled_for": _day(0),
                "created_at": _iso(0, 8),
                "unsubscribe_token": accra_token,
                "opt_out": demo_footer(accra_token),
            },
            {
                "lead_id": lead_rows["Gulf Bridge Trading LLC"]["id"],
                "to_email": lead_rows["Gulf Bridge Trading LLC"]["email"],
                "subject": "Your Lagos door-to-door rate — Gulf Bridge cargo",
                "body": (
                    "Hi Rashid,\n\n"
                    "Thanks for the details on the machinery shipment to Lagos. "
                    "We can coordinate the full move — Jebel Ali pickup, sea freight, port handling and delivery to the consignee — with photo updates at each stage.\n\n"
                    "To confirm the rate, I just need the total weight/volume and whether the cargo is stackable. "
                    "Reply with those two details and I'll send the quote within one business day.\n\n"
                    "Best regards,\n"
                    "salesatintlogistics\nSalesTC Intl Logistics\n"
                    "Air · Sea · Road, door to door\n"
                    "+234 707 089 4468"
                ),
                "sequence_step": 2,
                "template": "follow_up",
                "status": "draft",
                "scheduled_for": _day(0),
                "created_at": _iso(0, 8),
                "unsubscribe_token": gulf_token,
                "opt_out": demo_footer(gulf_token),
            },
        ]

        for draft in drafts:
            conn.execute(
                """
                INSERT INTO email_drafts
                    (lead_id, to_email, subject, body, sequence_step, template,
                     status, scheduled_for, created_at, updated_at, unsubscribe_token)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    draft["lead_id"],
                    draft["to_email"],
                    draft["subject"],
                    draft["body"] + draft["opt_out"],
                    draft["sequence_step"],
                    draft["template"],
                    draft["status"],
                    draft["scheduled_for"],
                    draft["created_at"],
                    draft["created_at"],
                    draft["unsubscribe_token"],
                ),
            )

        posts = [
            {
                "platform": "LinkedIn",
                "body": (
                    "Shipping a vehicle from the USA to Nigeria? Three checks before it leaves the lot:\n\n"
                    "1. Confirm the title matches the VIN.\n"
                    "2. Photograph every panel before loading.\n"
                    "3. Agree who handles port clearance and final delivery.\n\n"
                    "We move vehicles door to door — pickup, sea freight, clearance coordination and delivery — "
                    "with photo updates at each stage.\n\n"
                    "Send the route and we'll reply with a clear rate within one business day."
                ),
                "media_note": "Photo of a vehicle being loaded into a container.",
                "hashtags": "#FreightForwarding #VehicleShipping #ImportExport #NigeriaLogistics",
                "scheduled_for": _day(0),
            },
            {
                "platform": "Instagram",
                "body": (
                    "From the yard to the port to the door. 🚢\n\n"
                    "This week's move: heavy machinery from Dubai to Lagos, with photo updates at loading, "
                    "transhipment and delivery.\n\n"
                    "Air, sea or road — tell us what you're moving and we'll plan the full route.\n\n"
                    "#FreightForwarder #ProjectCargo #HeavyMachinery #LagosPort"
                ),
                "media_note": "Carousel: machinery loaded, container sealed, port arrival, delivery.",
                "hashtags": "",
                "scheduled_for": _day(0),
            },
            {
                "platform": "Facebook",
                "body": (
                    "Medical supplies can't sit in a warehouse waiting for answers.\n\n"
                    "We coordinate time-critical air freight with priority handling, clearance follow-up and "
                    "door delivery — one contact from pickup to handover.\n\n"
                    "If you import medical or general goods, message us the route for a quote."
                ),
                "media_note": "Cargo being scanned at the airport.",
                "hashtags": "#MedicalLogistics #AirFreight #DoorToDoor",
                "scheduled_for": _day(0),
            },
        ]

        for post in posts:
            conn.execute(
                """
                INSERT INTO social_posts
                    (platform, body, media_note, hashtags, status, scheduled_for, created_at)
                VALUES (?, ?, ?, ?, 'draft', ?, ?)
                """,
                (
                    post["platform"],
                    post["body"],
                    post["media_note"],
                    post["hashtags"],
                    post["scheduled_for"],
                    _iso(0, 8),
                ),
            )

        manager.log_activity(
            conn,
            "manager",
            "demo_data",
            "Loaded 9 demo leads, 2 email drafts and 3 social posts.",
            {"source": DEMO_MARKER},
        )
        lead_scout.rescore_all(conn)
        result = manager.generate_daily_plan(conn)

    print(f"Demo data loaded. {result['created']} tasks created for today.")
    print("Dashboard: python app.py serve  →  http://127.0.0.1:8787")
    return True


if __name__ == "__main__":
    seed_demo(force="--force" in sys.argv)
