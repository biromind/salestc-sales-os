"""Business profile, agent registry and daily targets.

Everything here is derived from the public SalesTC Intl Logistics website so
every agent speaks with one voice. Edit this file to change the offer, routes
or daily targets.
"""

from __future__ import annotations

import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent

BUSINESS = {
    "name": "SalesTC Intl Logistics",
    "short_name": "SalesTC",
    "brand_handle": "salesatintlogistics",
    "tagline": "Global freight forwarding — air, sea and road, door to door.",
    "email": "salesatintlogistics@mailhubz.com",
    "whatsapp": "+234 707 089 4468",
    "whatsapp_url": "https://wa.me/2347070894468",
    "website": "https://salestcintllogistics.netlify.app",
    "hours": "Mon–Fri, 08:00–18:00",
    "reply_promise": "We reply within one business day.",
    "poster_name": "salesatintlogistics-campaign-poster-square.png",
    "poster_path": "static/assets/salesatintlogistics-campaign-poster-square.png",
    "services": [
        "Air freight",
        "Sea freight (FCL and consolidated)",
        "Road freight and final-mile delivery",
        "Vehicles and machinery shipping",
        "Project and bulk cargo",
        "Medical and general goods",
    ],
    "routes": [
        "USA",
        "Canada",
        "Europe / UK",
        "Dubai",
        "Ghana",
        "Nigeria",
        "Australia",
        "Other African countries",
    ],
    "cargo_types": [
        "Vehicles",
        "Buses and trucks",
        "Heavy machinery",
        "Project cargo",
        "Bulk cargo",
        "Medical supplies",
        "General goods",
    ],
    "differentiators": [
        "Door-to-door coordination, not just port-to-port",
        "One contact and one invoice",
        "Photo updates at loading, transfer and delivery",
        "Cargo-specific handling for vehicles, machinery and medical goods",
    ],
    "signature": (
        "salesatintlogistics\n"
        "SalesTC Intl Logistics\n"
        "Air · Sea · Road freight, door to door\n"
        "WhatsApp: +234 707 089 4468\n"
        "salesatintlogistics@mailhubz.com"
    ),
}

# The active sales campaign. Outreach is written towards this target market,
# regardless of where the prospect is based (e.g. US dealers → Nigeria).
CAMPAIGN = {
    "source_market": os.getenv("CAMPAIGN_SOURCE_MARKET", "USA"),
    "target_market": os.getenv("CAMPAIGN_TARGET_MARKET", "Nigeria"),
}

# Who the Lead Scout should look for (used from Step 2 onward).
IDEAL_CUSTOMER = {
    "segments": [
        "Vehicle dealers and auto importers",
        "Heavy equipment and machinery importers",
        "Building materials and project cargo buyers",
        "Medical supply distributors",
        "Exporters of agricultural and manufactured goods",
        "Trading companies moving cargo between Dubai, Asia, Europe and Africa",
    ],
    "signals": [
        "Company website mentions importing, exporting, distribution or procurement",
        "Ships vehicles, machinery, project cargo or medical goods",
        "Trades with or from USA, Canada, Europe, Dubai, Ghana, Nigeria or Australia",
        "Has a named procurement, logistics or operations contact",
    ],
    "disqualifiers": [
        "Consumer-only businesses with no cargo volume",
        "Direct competitors unless a partnership angle exists",
        "Generic directories with no verifiable company website",
    ],
}

DAILY_TARGETS = {
    "new_leads": 10,
    "followups": 15,
    "emails": 25,
    "social_posts": 1,
}

# The four agents. Steps 4–5 are wired into the dashboard but are built next.
AGENTS = [
    {
        "id": "manager",
        "name": "Sales Manager",
        "role": "Plans the day, assigns tasks, chases follow-ups and reports numbers.",
        "status": "active",
        "step": 1,
    },
    {
        "id": "lead_scout",
        "name": "Lead Scout",
        "role": "Finds importers, exporters and shippers, then verifies contact emails.",
        "status": "active",
        "step": 2,
    },
    {
        "id": "email",
        "name": "Email Agent",
        "role": "Drafts personalized outreach and follow-ups for your approval, then sends.",
        "status": "active",
        "step": 3,
    },
    {
        "id": "social",
        "name": "Social Agent",
        "role": "Creates and schedules daily LinkedIn, Instagram and Facebook posts for review.",
        "status": "active",
        "step": 4,
    },
]

TASK_CATEGORIES = {
    "lead_research": {"label": "Lead research", "agent": "lead_scout"},
    "outreach": {"label": "Outreach", "agent": "email"},
    "follow_up": {"label": "Follow-up", "agent": "email"},
    "quote": {"label": "Quote", "agent": "manager"},
    "social": {"label": "Social", "agent": "social"},
    "admin": {"label": "Admin", "agent": "manager"},
}

PIPELINE_STAGES = [
    "new",
    "contacted",
    "replied",
    "qualified",
    "quoted",
    "won",
    "lost",
    "unsubscribed",
]

ACTIVE_PIPELINE = ("new", "contacted", "replied", "qualified", "quoted")


def load_env(path: Path | None = None) -> None:
    """Load a simple KEY=VALUE .env file without third-party packages."""
    env_path = path or (BASE_DIR / ".env")
    if not env_path.exists():
        return
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value
