"""The Social Agent.

Approval-first daily content for SalesTC Intl Logistics (salesatintlogistics).
Creates platform-specific drafts, stores them for review, and tracks manual
publishing. No API posting without explicit credentials/integration.
"""

from __future__ import annotations

import json
import re
import sqlite3
from datetime import date, datetime, timedelta

from core.activity import log_activity, now_iso
from core.config import BUSINESS, DAILY_TARGETS

PLATFORMS = ("LinkedIn", "Instagram", "Facebook")
POST_STATUSES = {"draft", "approved", "scheduled", "posted", "canceled"}
EDITABLE = {"platform", "body", "hashtags", "media_note", "scheduled_for", "status"}
MAX_BODY = 5000

ROUTE_PHRASES = [
    "USA / Canada / Europe / UK to West Africa",
    "Dubai to Ghana and Nigeria",
    "door-to-door air, sea and road freight",
    "project cargo, vehicles and medical supplies",
]

CAMPAIGNS = {
    "usa-vehicles-nigeria": {
        "label": "USA vehicles to Nigeria",
        "route": "USA to Nigeria",
        "cargo": "vehicles (cars, SUVs, trucks, buses)",
        "audience": "car dealers, auto importers, and individual buyers",
        "proof": "Photo updates at pickup, port loading, arrival and handover.",
        "hashtags": {
            "LinkedIn": "#CarShipping #VehicleShipping #USAToNigeria #AutoImport #FreightForwarding #RoRo #ContainerShipping #Logistics",
            "Instagram": "#CarShipping #VehicleShipping #USAToNigeria #NigeriaCarDealers #AutoImport #RoRo #ContainerShipping #DoorToDoor #salesatintlogistics",
            "Facebook": "#CarShipping #VehicleShipping #USAToNigeria #NigeriaCars #AutoImport #FreightForwarding",
        },
    }
}
DEFAULT_CAMPAIGN = "usa-vehicles-nigeria"

CTA_BY_PLATFORM = {
    "LinkedIn": "Need a route quote? Message us with origin, destination, cargo type and ready date.",
    "Instagram": "DM for a quote. Send origin, destination, cargo and timeline.",
    "Facebook": "Send us a message for a quote — origin, destination, cargo type and ready date.",
}

HASHTAGS = {
    "LinkedIn": "#FreightForwarding #Logistics #AirFreight #SeaFreight #SupplyChain #ImportExport #WestAfrica",
    "Instagram": "#FreightForwarding #Logistics #AirFreight #SeaFreight #CargoShipping #ImportExport #DoorToDoor #salesatintlogistics",
    "Facebook": "#FreightForwarding #Logistics #AirFreight #SeaFreight #CargoShipping #ImportExport",
}


def _clean(value) -> str:
    return str(value or "").strip()


def _platform(value: str) -> str:
    raw = _clean(value).lower()
    for platform in PLATFORMS:
        if platform.lower() == raw:
            return platform
    raise ValueError("Platform must be LinkedIn, Instagram or Facebook.")


def _status(value: str) -> str:
    status = _clean(value).lower() or "draft"
    if status not in POST_STATUSES:
        raise ValueError("Invalid post status.")
    return status


def _normalize_date(value) -> str | None:
    raw = _clean(value)
    if not raw:
        return None
    try:
        return datetime.strptime(raw[:10], "%Y-%m-%d").date().isoformat()
    except ValueError as exc:
        raise ValueError("Date must be YYYY-MM-DD.") from exc


def _display_date(day: str | None = None) -> str:
    target = datetime.strptime((day or date.today().isoformat())[:10], "%Y-%m-%d").date()
    return target.strftime("%d %b %Y")


def post_counts(conn: sqlite3.Connection) -> dict:
    rows = conn.execute(
        "SELECT status, COUNT(*) AS count FROM social_posts GROUP BY status"
    ).fetchall()
    counts = {row["status"]: int(row["count"]) for row in rows}
    today = date.today().isoformat()
    scheduled_today = conn.execute(
        "SELECT COUNT(*) FROM social_posts WHERE status IN ('draft','approved','scheduled') AND scheduled_for = ?",
        (today,),
    ).fetchone()[0]
    posted_7d = conn.execute(
        "SELECT COUNT(*) FROM social_posts WHERE status='posted' AND substr(published_at,1,10) >= ?",
        ((date.today() - timedelta(days=7)).isoformat(),),
    ).fetchone()[0]
    return {
        "draft": counts.get("draft", 0),
        "approved": counts.get("approved", 0),
        "scheduled": counts.get("scheduled", 0),
        "posted": counts.get("posted", 0),
        "canceled": counts.get("canceled", 0),
        "scheduled_today": int(scheduled_today or 0),
        "posted_7d": int(posted_7d or 0),
        "total": sum(counts.values()),
    }


def list_posts(conn: sqlite3.Connection, *, status: str = "", platform: str = "", limit: int = 100) -> list[dict]:
    clauses = []
    params: list = []
    if status:
        clauses.append("status = ?")
        params.append(_status(status))
    if platform:
        clauses.append("lower(platform) = lower(?)")
        params.append(_platform(platform))
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    rows = conn.execute(
        f"""
        SELECT * FROM social_posts
        {where}
        ORDER BY
            CASE status
                WHEN 'draft' THEN 0 WHEN 'approved' THEN 1
                WHEN 'scheduled' THEN 2 WHEN 'posted' THEN 3 ELSE 4 END,
            COALESCE(scheduled_for, substr(created_at,1,10)) DESC,
            id DESC
        LIMIT ?
        """,
        (*params, max(1, min(int(limit), 300))),
    ).fetchall()
    return [decorate_post(dict(row)) for row in rows]


def get_post(conn: sqlite3.Connection, post_id: int) -> dict | None:
    row = conn.execute("SELECT * FROM social_posts WHERE id = ?", (post_id,)).fetchone()
    return decorate_post(dict(row)) if row else None


def _media_note(platform: str) -> str:
    poster = BUSINESS.get("poster_name") or "salesatintlogistics-poster.jpeg"
    if platform == "Instagram":
        return f"Use {poster} (1080x1080) as slide 1; add a cargo/route photo as slide 2."
    if platform == "Facebook":
        return f"Attach {poster} and add a short route caption. Pin if it performs well."
    return f"Attach {poster} or a shipment/route image. Keep text readable on mobile."


def _hashtags(platform: str, campaign: dict | None = None) -> str:
    if campaign and campaign.get("hashtags", {}).get(platform):
        return campaign["hashtags"][platform]
    return HASHTAGS.get(platform, "")


def _body_for(platform: str, angle: dict, campaign: dict | None = None) -> str:
    brand = BUSINESS.get("brand_handle") or "salesatintlogistics"
    lines = [angle["headline"], "", angle["body"], ""]
    lines.append("What we handle:")
    for item in angle.get("handles") or BUSINESS["services"][:4]:
        lines.append(f"- {item}")
    lines.append("")
    lines.append("Route focus: " + (angle.get("route") or ", ".join(BUSINESS["routes"][:6]) + "."))
    lines.append("")
    lines.append(angle["proof"])
    lines.append("")
    lines.append(CTA_BY_PLATFORM[platform])
    if platform == "Instagram":
        lines.append("")
        lines.append(f"Brand: @{brand}")
        lines.append(_hashtags(platform, campaign))
    elif platform == "Facebook":
        lines.append("")
        lines.append(f"{BUSINESS['website']} | WhatsApp {BUSINESS['whatsapp']}")
        lines.append(_hashtags(platform, campaign))
    else:
        lines.append("")
        lines.append(f"{BUSINESS['name']} | WhatsApp {BUSINESS['whatsapp']}")
        lines.append(BUSINESS["website"])
        lines.append(_hashtags(platform, campaign))
    return "\n".join(lines).strip()


def _angles(day: str, campaign_key: str | None = None) -> list[dict]:
    label = _display_date(day)
    key = (campaign_key or DEFAULT_CAMPAIGN).strip().lower()
    campaign = CAMPAIGNS.get(key)
    if campaign and key == "usa-vehicles-nigeria":
        route = campaign["route"]
        cargo = campaign["cargo"]
        return [
            {
                "key": "route",
                "headline": f"Shipping a vehicle from USA to Nigeria? We handle it door to door.",
                "body": (
                    f"salesatintlogistics coordinates {cargo} from pickup in the USA to delivery in Nigeria. "
                    "We handle the shipping plan, export/loading coordination, and destination handoff so you’re not chasing multiple agents."
                ),
                "route": f"{route} (door-to-door).",
                "handles": [
                    "Cars, SUVs, trucks and buses",
                    "RoRo and container shipping options",
                    "Pickup coordination + port delivery",
                    "Updates from pickup to handover",
                ],
                "proof": campaign["proof"],
            },
            {
                "key": "buyer",
                "headline": "USA car import to Nigeria — clear process, one contact.",
                "body": (
                    "For auto dealers and buyers importing from the USA, the real win is a clean process: "
                    "right documents, right shipping method, and clear updates. We make the route simple and trackable."
                ),
                "route": f"{route}.",
                "handles": [
                    "Dealer/buyer vehicle shipments",
                    "Auction/lot pickup coordination",
                    "Consolidation where suitable",
                    "Door delivery support in Nigeria",
                ],
                "proof": f"Campaign focus ({label}): USA vehicles to Nigeria. Ask for a quote with vehicle type + pickup city.",
            },
            {
                "key": "tip",
                "headline": "Before shipping your car USA → Nigeria: 3 checks.",
                "body": (
                    "1. Confirm the vehicle title/VIN details match the purchase documents.\n"
                    "2. Share pickup location, vehicle type, and running/non-running condition.\n"
                    "3. Choose RoRo or container based on budget, timeline, and protection needs."
                ),
                "route": f"{route}.",
                "handles": [
                    "Vehicle shipping guidance",
                    "RoRo / container options",
                    "Pickup + export coordination",
                    "Nigeria delivery handoff",
                ],
                "proof": "Send the vehicle details and we’ll advise the best shipping option.",
            },
            {
                "key": "roro",
                "headline": "RoRo or container for your USA → Nigeria car?",
                "body": (
                    "RoRo is usually the lower-cost option for a running vehicle. A container gives "
                    "more protection and works better for multiple cars, high-value vehicles or "
                    "non-running units. We compare the two against your budget and timeline before you book."
                ),
                "route": f"{route}.",
                "handles": [
                    "RoRo and container options",
                    "Running and non-running vehicles",
                    "Vehicle condition checks",
                    "Delivery handoff in Nigeria",
                ],
                "proof": "Tell us the vehicle and we’ll recommend the shipping method — not the other way around.",
            },
            {
                "key": "docs",
                "headline": "Paperwork for USA → Nigeria vehicle shipping: the short list.",
                "body": (
                    "Most delays start with documents. Have the title and bill of sale ready, confirm "
                    "the VIN matches, and tell us early if a power of attorney or extra ID is needed. "
                    "We check the file before pickup so the shipment does not stall at the port."
                ),
                "route": f"{route}.",
                "handles": [
                    "Document review before pickup",
                    "VIN / title verification guidance",
                    "Export coordination",
                    "Destination clearance support",
                ],
                "proof": "A clean file is the fastest route from pickup to handover.",
            },
            {
                "key": "timeline",
                "headline": "What happens after we collect your car? A simple timeline.",
                "body": (
                    "Pickup and condition photos → export paperwork → port loading → sea freight → "
                    "arrival and clearance → delivery to your address. One contact follows the whole "
                    "file and sends an update at each stage."
                ),
                "route": f"{route}, step by step.",
                "handles": [
                    "Pickup and condition photos",
                    "Export/loading coordination",
                    "Arrival and clearance handoff",
                    "Final delivery support",
                ],
                "proof": "No guessing where the car is — you get updates at every stage.",
            },
            {
                "key": "condition",
                "headline": "Running or non-running? Tell us before you book.",
                "body": (
                    "A non-running car needs different handling and equipment at pickup and loading. "
                    "Share the condition, keys, and whether it can roll and steer. It avoids "
                    "surprise charges and last-minute changes on shipping day."
                ),
                "route": f"{route}.",
                "handles": [
                    "Running / non-running vehicle handling",
                    "Pickup equipment coordination",
                    "RoRo vs container advice",
                    "Loading supervision",
                ],
                "proof": "Accurate condition details keep the quote accurate.",
            },
            {
                "key": "dealers",
                "headline": "Shipping 2–5 cars to Nigeria? Ask about consolidation.",
                "body": (
                    "For dealers and buyers moving a small batch, consolidation can reduce cost and "
                    "keep the paperwork in one file. We group compatible vehicles and coordinate "
                    "pickup from different lots where practical."
                ),
                "route": f"{route}.",
                "handles": [
                    "Multi-vehicle and dealer shipments",
                    "Auction / lot pickup coordination",
                    "Consolidation where suitable",
                    "Delivery across Nigeria",
                ],
                "proof": "One plan for the whole batch instead of five separate files.",
            },
            {
                "key": "proof",
                "headline": "Photo updates, not guesswork.",
                "body": (
                    "You should not have to chase five people to learn where your vehicle is. "
                    "We send photos at pickup, loading and handover, and keep one contact on the file "
                    "from the first message to delivery."
                ),
                "route": f"{route}.",
                "handles": [
                    "One named contact",
                    "Photos at pickup and loading",
                    "Port and arrival updates",
                    "Delivery confirmation",
                ],
                "proof": "One contact. One plan. Clear updates throughout.",
            },
            {
                "key": "faq",
                "headline": "3 questions we get about USA → Nigeria car shipping.",
                "body": (
                    "How long does it take? It depends on route, sailing and clearance. Can I ship a "
                    "non-running car? Yes, with the right handling. Do you deliver beyond the port? "
                    "Yes — we coordinate final delivery in Nigeria."
                ),
                "route": f"{route}.",
                "handles": [
                    "Transit-time guidance",
                    "Non-running vehicle options",
                    "Port-to-door delivery",
                    "Quote by vehicle type",
                ],
                "proof": "Ask your question with the vehicle details and we’ll answer directly.",
            },
            {
                "key": "auction",
                "headline": "Bought a car at a US auction? We can collect it.",
                "body": (
                    "Auction and lot pickups are part of the route, not a separate problem. Send the "
                    "lot location, vehicle details and release timing, and we’ll arrange collection "
                    "and the shipping plan to Nigeria."
                ),
                "route": f"{route}.",
                "handles": [
                    "Auction and lot pickup",
                    "Release-timing coordination",
                    "Export paperwork support",
                    "Nigeria handoff",
                ],
                "proof": "From auction lot to your door, coordinated in one file.",
            },
            {
                "key": "destination",
                "headline": "Lagos, Abuja, Port Harcourt — delivery beyond the port.",
                "body": (
                    "Arrival at a Nigerian port is not the finish line. We coordinate clearance "
                    "handoff and onward delivery so the vehicle reaches the buyer’s address, not "
                    "just the terminal."
                ),
                "route": f"{route}, door to door.",
                "handles": [
                    "Port arrival coordination",
                    "Clearance handoff",
                    "Inland transport in Nigeria",
                    "Final delivery confirmation",
                ],
                "proof": "Door-to-door means the last mile is included in the plan.",
            },
        ]
    return [
        {
            "key": "route",
            "headline": "Door-to-door freight, handled by one team.",
            "body": (
                f"Moving cargo across borders should not mean chasing five vendors. "
                f"We coordinate pickup, freight, clearance handoff and final delivery "
                f"across {ROUTE_PHRASES[0]} and {ROUTE_PHRASES[1]}."
            ),
            "route": ", ".join(BUSINESS["routes"][:6]) + ".",
            "handles": BUSINESS["services"][:4],
            "proof": "You get one contact, one plan, and photo updates at loading, transfer and delivery.",
        },
        {
            "key": "cargo",
            "headline": "Vehicles, machinery, medical supplies — shipped with the right handling.",
            "body": (
                "Different cargo needs different handling. We plan around cargo type, route, "
                "timeline and delivery point so importers and exporters know what happens next."
            ),
            "route": ", ".join(BUSINESS["routes"][:6]) + ".",
            "handles": BUSINESS["services"][:4],
            "proof": f"Current focus routes ({label}): USA, Canada, Europe/UK, Dubai to Ghana, Nigeria and other African destinations.",
        },
        {
            "key": "tip",
            "headline": "Before you ship: 3 details that prevent delays.",
            "body": (
                "1. Confirm pickup address and cargo readiness date.\n"
                "2. Share cargo dimensions/weight and documents early.\n"
                "3. Decide door-to-door vs port delivery before booking."
            ),
            "route": ", ".join(BUSINESS["routes"][:6]) + ".",
            "handles": BUSINESS["services"][:4],
            "proof": "Small details before pickup save days at origin and destination.",
        },
    ]


def _pick_angles(
    day: str,
    count: int = 3,
    campaign_key: str | None = None,
    exclude: set[str] | None = None,
) -> list[dict]:
    """Rotate angles by day, skipping headlines used recently on this platform."""
    angles = _angles(day, campaign_key=campaign_key)
    offset = datetime.strptime(day[:10], "%Y-%m-%d").toordinal() % len(angles)
    ordered = angles[offset:] + angles[:offset]
    if exclude:
        ordered = [angle for angle in ordered if angle["headline"] not in exclude]
    return ordered[:count]


def generate_daily_posts(conn: sqlite3.Connection, day: str | None = None, replace_open: bool = False, campaign: str | None = None) -> dict:
    target_day = _normalize_date(day) or date.today().isoformat()
    campaign_key = (campaign or DEFAULT_CAMPAIGN).strip().lower()
    campaign_def = CAMPAIGNS.get(campaign_key)
    if replace_open:
        conn.execute(
            "DELETE FROM social_posts WHERE scheduled_for = ? AND status IN ('draft','approved')",
            (target_day,),
        )
    created = 0
    skipped = 0
    items = []

    # Remember what each platform has said recently so the daily generator
    # does not publish the same angle twice in a row.
    cutoff = (date.today() - timedelta(days=14)).isoformat()
    recent: dict[str, set[str]] = {}
    for row in conn.execute(
        """
        SELECT platform, body FROM social_posts
        WHERE scheduled_for >= ? AND status != 'canceled'
        """,
        (cutoff,),
    ):
        recent.setdefault(row["platform"], set()).add(
            _clean(row["body"]).split("\n", 1)[0]
        )

    used_today: set[str] = set()
    for platform in PLATFORMS:
        excluded = set(recent.get(platform, set())) | used_today
        candidates = _pick_angles(
            target_day,
            len(PLATFORMS),
            campaign_key=campaign_key,
            exclude=excluded,
        )
        if not candidates:
            candidates = _pick_angles(target_day, len(PLATFORMS), campaign_key=campaign_key)
        angle = candidates[0]
        used_today.add(angle["headline"])

        existing = conn.execute(
            """
            SELECT id FROM social_posts
            WHERE platform = ? AND scheduled_for = ? AND status != 'canceled'
            """,
            (platform, target_day),
        ).fetchone()
        if existing:
            skipped += 1
            items.append(get_post(conn, int(existing["id"])))
            continue
        now = now_iso()
        cursor = conn.execute(
            """
            INSERT INTO social_posts
                (platform, body, media_note, hashtags, status, scheduled_for, created_at)
            VALUES (?, ?, ?, ?, 'draft', ?, ?)
            """,
            (
                platform,
                _body_for(platform, angle, campaign=campaign_def),
                _media_note(platform),
                _hashtags(platform, campaign_def),
                target_day,
                now,
            ),
        )
        post = get_post(conn, int(cursor.lastrowid))
        items.append(post)
        created += 1
    if created:
        log_activity(
            conn,
            "social",
            "posts_generated",
            f"Generated {created} social draft{'s' if created != 1 else ''} for {_display_date(target_day)}",
            {"day": target_day, "created": created, "skipped": skipped, "campaign": campaign_key},
        )
    return {"day": target_day, "created": created, "skipped": skipped, "campaign": campaign_key, "posts": items}


def create_post(conn: sqlite3.Connection, payload: dict) -> dict:
    platform = _platform(payload.get("platform") or "LinkedIn")
    body = _clean(payload.get("body"))
    if not body:
        raise ValueError("Post body is required.")
    if len(body) > MAX_BODY:
        raise ValueError("Post body is too long.")
    scheduled_for = _normalize_date(payload.get("scheduled_for")) or date.today().isoformat()
    status = _status(payload.get("status") or "draft")
    hashtags = _clean(payload.get("hashtags")) or HASHTAGS.get(platform, "")
    media_note = _clean(payload.get("media_note")) or _media_note(platform)
    now = now_iso()
    cursor = conn.execute(
        """
        INSERT INTO social_posts
            (platform, body, media_note, hashtags, status, scheduled_for, published_at, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            platform,
            body,
            media_note,
            hashtags,
            status,
            scheduled_for,
            now if status == "posted" else None,
            now,
        ),
    )
    post = get_post(conn, int(cursor.lastrowid))
    log_activity(conn, "social", "post_created", f"{platform} post created", {"post_id": post["id"]})
    return post


def update_post(conn: sqlite3.Connection, post_id: int, fields: dict) -> dict:
    post = get_post(conn, post_id)
    if post is None:
        raise ValueError("Post not found.")
    updates = {}
    for key, value in (fields or {}).items():
        if key not in EDITABLE:
            continue
        if key == "platform":
            updates["platform"] = _platform(value)
        elif key == "status":
            updates["status"] = _status(value)
        elif key == "scheduled_for":
            updates["scheduled_for"] = _normalize_date(value)
        else:
            updates[key] = _clean(value)
    if "body" in updates and not updates["body"]:
        raise ValueError("Post body cannot be empty.")
    if "body" in updates and len(updates["body"]) > MAX_BODY:
        raise ValueError("Post body is too long.")
    if not updates:
        return post
    if updates.get("status") == "posted" and not post.get("published_at"):
        updates["published_at"] = now_iso()
    if updates.get("status") in {"draft", "approved", "scheduled", "canceled"}:
        updates["published_at"] = None
    sets = ", ".join(f"{key} = ?" for key in updates)
    params = list(updates.values()) + [post_id]
    conn.execute(f"UPDATE social_posts SET {sets} WHERE id = ?", params)
    updated = get_post(conn, post_id)
    log_activity(conn, "social", "post_updated", f"{updated['platform']} post updated", {"post_id": post_id, "status": updated["status"]})
    return updated


def mark_post(conn: sqlite3.Connection, post_id: int, status: str) -> dict:
    return update_post(conn, post_id, {"status": status})


def delete_post(conn: sqlite3.Connection, post_id: int) -> bool:
    post = get_post(conn, post_id)
    if post is None:
        return False
    conn.execute("DELETE FROM social_posts WHERE id = ?", (post_id,))
    log_activity(conn, "social", "post_deleted", f"{post['platform']} post deleted", {"post_id": post_id})
    return True


def decorate_post(post: dict) -> dict:
    body = _clean(post.get("body"))
    post["char_count"] = len(body)
    post["hashtag_count"] = len(re.findall(r"#\w+", body + " " + _clean(post.get("hashtags"))))
    post["over_limit"] = (
        (post.get("platform") == "LinkedIn" and len(body) > 3000)
        or (post.get("platform") == "Instagram" and len(body) > 2200)
        or (post.get("platform") == "Facebook" and len(body) > 63206)
    )
    post["warnings"] = []
    if post["over_limit"]:
        post["warnings"].append("Body is above the platform's common limit.")
    if post.get("platform") == "Instagram" and post["hashtag_count"] > 30:
        post["warnings"].append("Instagram posts should stay at 30 hashtags or fewer.")
    if not _clean(post.get("media_note")):
        post["warnings"].append("Add a media note so the post is ready to publish.")
    post["poster_name"] = BUSINESS.get("poster_name")
    post["poster_url"] = "/static/assets/" + (BUSINESS.get("poster_name") or "")
    return post


def status(conn: sqlite3.Connection) -> dict:
    return {
        "counts": post_counts(conn),
        "platforms": list(PLATFORMS),
        "brand_handle": BUSINESS.get("brand_handle"),
        "poster_name": BUSINESS.get("poster_name"),
        "poster_url": "/static/assets/" + (BUSINESS.get("poster_name") or ""),
        "posting_mode": "manual",  # API publishing is not connected yet
        "targets": {"social_posts": DAILY_TARGETS.get("social_posts", 1)},
        "campaigns": [{"key": k, "label": v["label"]} for k, v in CAMPAIGNS.items()],
        "default_campaign": DEFAULT_CAMPAIGN,
    }
