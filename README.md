# SalesTC Sales OS

A small, local **sales department of agents** for SalesTC Intl Logistics — built to grow into four agents that share one pipeline and one dashboard:

| Agent | Status | Job |
|---|---|---|
| **Sales Manager** | ✅ **Built (Step 1)** | Plans the day, creates tasks, tracks follow-ups, writes the daily digest |
| **Lead Scout** | ✅ **Built (Step 2)** | Imports CSV lists, finds public emails, verifies domains, scores leads against your ICP |
| **Email Agent** | ✅ **Built (Step 3)** | Drafts personalized outreach, approval queue, capped sending, unsubscribe + reply detection |
| Social Agent | Next (Step 4) | Daily LinkedIn, Instagram and Facebook content and scheduling |

The design is **approval-first**: agents prepare work, you approve it in the dashboard. Nothing is sent or published behind your back.

---

## Quick start (no dependencies)

Requires Python 3.10+ only. No pip install, no database server.

```bash
cd salestc-sales-os

# Show the dashboard with a realistic demo pipeline
python3 app.py initdb --demo
python3 app.py serve
```

Open **http://127.0.0.1:8787**

To start clean with your real pipeline instead of demo data:

```bash
python3 app.py initdb
python3 app.py serve
```

The manager will generate day-one tasks (source leads, check enquiries, create a social post).

### Useful commands

```bash
python3 app.py serve            # dashboard + background scheduler
python3 app.py plan             # generate today's tasks (also runs automatically)
python3 app.py digest           # write today's end-of-day report
python3 app.py status           # quick terminal summary
python3 app.py rescore          # re-score every lead against the current ICP
python3 app.py drafts           # generate outreach drafts for eligible leads
python3 app.py email-status     # email queue + sending setup (add --auth for SPF/DKIM/DMARC)
python3 app.py send --yes       # release approved drafts (respects the daily cap)
python3 app.py replies          # check the inbox for new replies (IMAP or POP3)
python3 app.py serve --port 8788

# Local test inbox (Mailpit, open source, no real delivery)
./scripts/run-local-mail.sh     # dashboard on :8788, inbox on :8025
```

Data lives in `data/sales.db` (SQLite). Back it up by copying that file. Override with `SALES_DB=/path/to/file.db`.

---

## What the Sales Manager actually does

Every morning (default 08:00) it reads the pipeline and builds a deduplicated task list:

- Work new leads that have no first contact yet
- Verify unverified email addresses, or find emails for leads without one
- Approve email drafts waiting in the queue
- Follow up with every lead whose `next_followup_date` is today or overdue
- Review or create today's social post
- Check email/WhatsApp for quote requests
- Close the day by logging outreach and reviewing numbers

It also writes a briefing ("4 new leads to work · 2 drafts to approve · 2 follow-ups due") and at 18:00 produces a digest with tasks completed, pipeline movement and what carried over.

Tasks can be added, completed, reopened or deleted from the dashboard. Completed work is logged in the activity feed.

### Daily loop

```
08:00  Manager plans the day
       → Lead Scout imports/scores/verifies leads    (Step 2 ✅)
       → Email Agent drafts outreach                 (Step 3 ✅)
       → You approve in the dashboard
       → Email Agent sends with caps + unsubscribe    (Step 3 ✅)
       → Social Agent prepares/publishes posts        (Step 4)
18:00  Manager writes the digest + tomorrow's focus
```

---

## What the Lead Scout does

Open **Lead pipeline** in the dashboard to import and work your list.

**Import CSV** — pick a file or paste rows. Headers are detected automatically, in any of these shapes:

| Field | Accepted headers |
|---|---|
| Company (required) | company, company_name, business, organization, account |
| Email | email, email_address, work_email |
| Contact | contact_name, contact_person, full_name, name |
| Role | role, title, job_title, position |
| Website | website, url, domain |
| Phone | phone, mobile, whatsapp, tel |
| Country | country, location, market |
| Trade type | trade_type, business_type, activity, import_export |
| Notes | notes, description, comments |

There is a **Template** download in the pipeline header. Importing never sends anything.

**Dedupe** — a row is skipped if its email, website domain, or company + country already exists. Suppressed emails are rejected on the way in.

**Email verification** — checks syntax, disposable domains and the domain's MX records through DNS-over-HTTPS (Cloudflare/Google). Results are cached for 30 days and shown as `valid`, `unknown`, `invalid`, `risky` or `suppressed`. It does **not** probe mailboxes over SMTP, so `valid` means the domain accepts mail, not that the person exists.

**Find emails** — for a lead with a website but no email, fetches the public homepage, `/contact`, `/contact-us` and `/about` (respecting `robots.txt`, blocking private addresses), then extracts and verifies the best address. Results are cached for 30 days.

**ICP score (0–100)** — trade type, country, cargo keywords (vehicles, machinery, project cargo, medical, agro), website, named contact, role, phone, business email, and referral source. Tiers: **A** 70+, **B** 45–69, **C** below 45. Edit `COUNTRY_WEIGHTS` and `score_lead()` in `core/leads.py` to tune it, then run `python3 app.py rescore`.

**Suppression** — marking a lead `unsubscribed` adds the address to the permanent suppression table; future imports and verifications reject it.

---

## What the Email Agent does

Open the **Email** tab. It is approval-first at every step.

**Generate drafts** — picks leads that are `new` or `contacted`, have an email that is not invalid/risky/suppressed/missing, and have no open draft. Each draft is personalized from the lead's trade type, country, cargo keywords, company and contact name, with a first touch and follow-up subject lines. Drafts land in **Needs review**; nothing sends on its own.

**Review queue** — edit the subject/body, approve, reject, restore a rejected draft, or delete it. Editing an approved draft moves it back to review so a human always sees the final text. The dialog flags missing personalization or opt-out text before you approve.

**Sending** — **Send approved** only sends `approved` drafts, only while sending is not paused, and never more than the daily cap (default 25, stored in settings). Before each send it re-checks suppression, lead status, the email's verification state and the cap. Every message gets a plain-text body, a physical-address footer, a one-click unsubscribe link (`/u/<token>`) and `List-Unsubscribe` headers. Sent drafts record the `Message-ID`; failures store the error so you can retry or reject.

**Unsubscribe** — the public `/u/<token>` page confirms opt-out (GET) and records it (POST). The address goes on the permanent suppression list, the lead is marked `unsubscribed`, and future drafts/imports reject it.

**Replies** — **Check replies** reads new inbox messages over IMAP (preferred) or POP3 (fallback) and matches them to leads by sender address, `In-Reply-To`, references or `Message-ID`. Matches mark the lead `replied`, log the reply and set the next follow-up. Reply checking needs inbox credentials; sending works without it.

**Local test inbox (free, open source)** — run `./scripts/run-local-mail.sh`. It downloads [Mailpit](https://github.com/axllent/mailpit), starts a local SMTP + POP3 server, and serves the dashboard on port 8788 with a **Test relay** badge. Messages are captured at `http://127.0.0.1:8025`, not delivered, so you can exercise sending, approvals, replies and unsubscribe safely. This is a test harness, not a live mail service.

**Domain auth** — **Check domain auth** looks up SPF, DKIM (`DKIM_SELECTOR._domainkey`) and DMARC over DNS-over-HTTPS and tells you what is missing before you ramp up volume.

**Setup status** — if SMTP is not configured, drafting and approval still work and the panel lists the missing settings. You can copy an approved email out and send it yourself until credentials are added.

---


```
salestc-sales-os/
├── app.py                 # local web app, JSON API, CLI
├── seed.py                # demo pipeline (reserved .example emails)
├── core/
│   ├── config.py          # business profile, ICP, targets, agent registry
│   ├── db.py              # SQLite schema, migrations and helpers
│   ├── activity.py        # shared activity log
│   ├── manager.py         # Sales Manager agent
│   ├── leads.py           # Lead Scout: import, verify, enrich, score
│   ├── emailer.py         # Email Agent: drafts, approval, SMTP send, IMAP/POP3 replies
│   └── scheduler.py       # daily plan + digest thread
├── scripts/               # local Mailpit test inbox (open source, no real delivery)
├── static/                # dashboard (no external assets, works offline)
├── data/sales.db          # your data (created at first run)
└── .env.example           # credentials for the next steps
```

## API (used by the dashboard)

| Method | Path | Purpose |
|---|---|---|
| GET | `/api/overview` | Everything the dashboard needs |
| GET | `/api/tasks?date=YYYY-MM-DD` | Tasks for a day |
| POST | `/api/tasks` | Add a task |
| PATCH | `/api/tasks/:id` | `{ "status": "done" }` |
| DELETE | `/api/tasks/:id` | Delete a task |
| POST | `/api/plan/run` | Generate today's plan |
| POST | `/api/digest/run` | Write today's digest |
| GET | `/api/leads?q=&tier=&status=` | Pipeline, filtered and scored |
| POST | `/api/leads` | Add a lead manually |
| PATCH | `/api/leads/:id` | Status, follow-up date, notes, contact fields |
| DELETE | `/api/leads/:id` | Delete a lead |
| POST | `/api/leads/:id/verify` | Verify one email (DNS/MX) |
| POST | `/api/leads/:id/enrich` | Find a public email on the lead's website |
| POST | `/api/leads/verify` | Bulk verify (limit 25) |
| POST | `/api/leads/enrich` | Bulk website check (limit 3) |
| GET | `/api/leads/template.csv` | Download the import template |
| POST | `/api/leads/import/preview` | Parse and preview a CSV without saving |
| POST | `/api/leads/import` | Commit a CSV import |
| GET | `/api/drafts?status=` | Email drafts (`draft`, `approved`, `sent`, `closed` = failed/canceled) |
| POST | `/api/drafts/generate` | Generate drafts for eligible leads |
| PATCH | `/api/drafts/:id` | Edit subject/body and/or set `status` (`draft`, `approved`, `canceled`) |
| DELETE | `/api/drafts/:id` | Delete a draft that is not sending |
| POST | `/api/drafts/send` | Send approved drafts within the cap |
| GET | `/api/email/status` | Queue counts, cap, remaining, missing setup |
| POST | `/api/email/pause` | `{ "paused": true }` to pause or resume sending |
| POST | `/api/email/check-replies` | Read new inbox messages over IMAP or POP3 and match replies |
| GET | `/api/email/replies` | Recent detected replies |
| GET | `/api/email/auth` | SPF/DKIM/DMARC lookup for the sending domain |
| GET/POST | `/u/:token` | Unsubscribe confirm / record |
| GET | `/api/social` | Social posts |
| GET | `/api/activity` | Activity feed |

Leads, drafts and social tables live in one SQLite file so each agent plugs into the same pipeline and dashboard.

---

## Step 4 → 5 (what comes next)

1. **Social Agent** — content calendar, post generation from routes/shipments, media prompts, LinkedIn and Meta scheduling.
2. **Automation & reporting** — deployment to a small VPS, backups, weekly numbers, error alerts.

### Enabling real email sending

Step 3 works end-to-end without credentials, but **sending is locked** until you add:

- **SMTP** — host, port, security (`starttls`/`ssl`), user and password (or app password)
- **`MAILING_ADDRESS`** — a real physical address for the CAN-SPAM footer
- **`PUBLIC_BASE_URL`** — the public URL that hosts the unsubscribe page (so links in the email work)
- **Inbox** (optional) — IMAP (preferred) or POP3 host, port, security, user and password for reply detection
- **DNS** — SPF, DKIM and DMARC published for the sending domain; check them with `python3 app.py email-status --auth`

Copy `.env.example` to `.env` and fill these in. Steps 1–2 need no credentials.

#### About `salestcintllogistics@astermail.org`

Aster Mail's **free plan does not expose IMAP/SMTP**. Desktop mail apps connect through [Aster Bridge](https://astermail.org/bridge), which is included from the **Star** plan ($2.42/mo billed yearly). Aster also publishes DMARC `p=reject` with strict alignment, so a third-party relay (Gmail, Brevo, etc.) **cannot send as `@astermail.org`** without failing DMARC. Live sending from that address therefore has to go through Aster.

Realistic options:

| Option | Cost | IMAP/SMTP | From address | Notes |
|---|---|---|---|---|
| **Mailhubz free** | $0 | Yes, app passwords | `you@mailhubz.com` | Instant signup, no card or phone; good for testing and low volume |
| **mail.ch free** | $0 | Yes | `you@mail.ch` | Established provider; signup may ask for more details |
| **Aster Star + Bridge** | ~$2.42/mo | Local Bridge | `salestcintllogistics@astermail.org` | Keeps your brand address; Bridge must stay running |
| **Gmail free account** | $0 | Yes, app password | `...@gmail.com` | Needs 2-Step Verification; account creation may be blocked |
| **Own domain + Zoho Mail Lite** | Domain ~$10/yr + ~$12/yr | Yes | `you@yourdomain.com` | Best long-term; Zoho's free plan is webmail-only (no IMAP) |
| **Local Mailpit** | $0 | SMTP + POP3 | Any (captured) | Open-source test harness; no real delivery |

For zero cost today, create a **Mailhubz** mailbox at https://mailhubz.com/signup (no card, no phone number). It gives a real IMAP/SMTP mailbox instantly. A new address on a shared free domain has weak reputation, so warm it up slowly (a few emails a day) and move to your own domain before any real campaign.

A working Mailhubz `.env` block:

```ini
SMTP_HOST=mail.mailhubz.com
SMTP_PORT=587
SMTP_SECURITY=starttls
SMTP_USER=you@mailhubz.com
SMTP_PASSWORD=your-mailbox-password
SMTP_FROM=you@mailhubz.com
SMTP_FROM_NAME=SalesTC Intl Logistics
MAILING_ADDRESS=SalesTC Intl Logistics, Lagos, Nigeria
PUBLIC_BASE_URL=https://your-public-dashboard.example

IMAP_HOST=mail.mailhubz.com
IMAP_PORT=993
IMAP_SECURITY=ssl
IMAP_USER=you@mailhubz.com
IMAP_PASSWORD=your-mailbox-password
IMAP_MAILBOX=INBOX
```

If Mailhubz is unavailable, **mail.ch** uses `smtp.mail.ch:587` (STARTTLS) and `imap.mail.ch:993` (SSL). A Gmail account works too once 2-Step Verification and an **App password** are set (`smtp.gmail.com:587` + `imap.gmail.com:993`).

After saving credentials, prove both directions with one command:

```bash
python3 app.py email-test
```

It logs in to SMTP, sends one message to your own address, then logs in to IMAP and counts the test message.

`PUBLIC_BASE_URL` must be a public address before you email real prospects; otherwise the unsubscribe link points at your laptop. For local testing, the Mailpit flow below is the safe option.

### Credentials needed for Step 4

- **Social:** Meta business account + page access token; LinkedIn company page (API access or assisted publishing).

---

## Compliance and deliverability guardrails

Cold B2B email is regulated (CAN-SPAM, GDPR/PECR, Nigeria's NDPA). The agents are designed to stay on the right side:

- Business contacts only, with a relevant reason to contact them
- Every email includes a clear opt-out; opt-outs go on a permanent suppression list
- Daily sending caps and warm-up limits; no bulk blasts on day one
- No LinkedIn scraping and no purchased contact lists
- You approve outreach before it leaves the building
- Personal data stays in a local SQLite file on your machine

Sending defaults: 25 emails/day, one open draft per lead per sequence step, a pause switch, and suppression re-checked at send time. Raise the cap gradually (e.g. 25 → 40 → 60) as your domain reputation holds. This is operational guidance, not legal advice. If you target the EU/UK at scale, confirm your lawful basis for B2B outreach with a professional.

---

## Notes

- The dashboard binds to `127.0.0.1` by default, so it is only reachable from this computer. Use `--host 0.0.0.0` only behind a firewall/auth proxy.
- Demo leads use reserved `.example` domains; the Email Agent refuses to send to reserved test domains unless it is in local capture mode.
- Timezone follows the computer's local clock. The scheduler runs while `app.py serve` is running.
