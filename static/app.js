const $ = (selector, root = document) => root.querySelector(selector);

const AGENT_NAMES = {
  manager: "Sales Manager",
  lead_scout: "Lead Scout",
  email: "Email Agent",
  social: "Social Agent",
};

const ACTIVITY_LABELS = {
  task_created: "created a task",
  task_done: "completed a task",
  task_reopened: "reopened a task",
  task_deleted: "deleted a task",
  daily_plan: "generated the daily plan",
  daily_digest: "wrote the daily digest",
  lead_added: "added a lead",
  lead_updated: "updated a lead",
  lead_deleted: "deleted a lead",
  csv_import: "imported leads from CSV",
  email_verified: "verified an email",
  bulk_verify: "verified emails",
  email_discovered: "found a public email",
  email_not_found: "checked a website",
  bulk_enrich: "checked websites for emails",
  draft_created: "created an email draft",
  drafts_generated: "prepared outreach drafts",
  draft_updated: "edited an email draft",
  draft_approved: "approved an email draft",
  draft_canceled: "rejected an email draft",
  draft_deleted: "deleted an email draft",
  email_sent: "sent an outreach email",
  email_failed: "hit a sending error",
  send_batch: "ran a sending batch",
  reply_received: "detected a reply",
  reply_check: "checked the inbox for replies",
  unsubscribed: "recorded an unsubscribe",
  sending_paused: "paused outbound sending",
  sending_resumed: "resumed outbound sending",
  demo_data: "loaded demo data",
};

const DRAFT_STEPS = { 1: "Intro", 2: "Follow-up", 3: "Close" };

const DRAFT_STATUS_LABELS = {
  draft: "Needs review",
  approved: "Approved",
  sending: "Sending",
  sent: "Sent",
  failed: "Failed",
  canceled: "Rejected",
};

const LEAD_STATUSES = [
  "new", "contacted", "replied", "qualified", "quoted", "won", "lost", "unsubscribed",
];

const TRADE_LABELS = {
  importer: "Importer",
  exporter: "Exporter",
  both: "Importer & exporter",
  shipper: "Shipper",
  forwarder: "Freight forwarder",
  carrier: "Carrier",
  other: "Other",
};

const state = {
  data: null,
  leads: [],
  scout: null,
  drafts: [],
  emailStatus: null,
  replies: [],
  draftFilter: "draft",
  posts: [],
  socialStatus: null,
  postFilter: "",
  postPlatform: "",
  view: "today",
  busy: false,
  toastTimer: null,
  importRows: [],
  importCsv: "",
  importFilename: "",
};

function esc(value) {
  return String(value ?? "").replace(/[&<>"']/g, (char) => {
    const map = { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" };
    return map[char];
  });
}

function shortTime(iso) {
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return "";
  const now = new Date();
  if (date.toDateString() === now.toDateString()) {
    return date.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
  }
  return date.toLocaleDateString([], { month: "short", day: "numeric" });
}

function showToast(message, isError = false) {
  const toast = $("#toast");
  toast.textContent = message;
  toast.classList.toggle("error", isError);
  toast.hidden = false;
  clearTimeout(state.toastTimer);
  state.toastTimer = setTimeout(() => {
    toast.hidden = true;
  }, 3600);
}

async function api(path, options = {}) {
  const response = await fetch(path, {
    headers: { "Content-Type": "application/json" },
    ...options,
  });
  let data = {};
  try {
    data = await response.json();
  } catch (error) {
    data = {};
  }
  if (!response.ok) {
    throw new Error(data.error || `Request failed (${response.status})`);
  }
  return data;
}

async function withBusy(button, label, task) {
  const original = button.textContent;
  button.disabled = true;
  button.textContent = label;
  try {
    return await task();
  } finally {
    button.disabled = false;
    button.textContent = original;
  }
}

/* ---------- rendering ---------- */

function renderMetrics(data) {
  const m = data.metrics;
  const cards = [
    {
      label: "New leads",
      value: m.new_leads,
      hint: "waiting for first contact",
      tone: m.new_leads > 0 ? "alert" : "",
    },
    {
      label: "Drafts to approve",
      value: m.drafts_pending,
      hint: "email, approval-first",
      tone: m.drafts_pending > 0 ? "alert" : "",
    },
    {
      label: "Follow-ups due",
      value: m.followups_due,
      hint: "today or overdue",
      tone: m.followups_due > 0 ? "alert" : "",
    },
    {
      label: "Open tasks",
      value: m.tasks_open,
      hint: `${m.tasks_done}/${m.tasks_total} done today`,
      tone: "",
    },
    {
      label: "Emails sent (7d)",
      value: m.emails_sent_7d,
      hint: "outreach volume",
      tone: m.emails_sent_7d > 0 ? "good" : "",
    },
    {
      label: "Replies",
      value: m.replies,
      hint: "leads who answered",
      tone: m.replies > 0 ? "good" : "",
    },
  ];

  $("#metrics").innerHTML = cards
    .map(
      (card) => `
      <article class="metric ${card.tone}">
        <div class="metric-label">${esc(card.label)}</div>
        <div class="metric-value">${esc(card.value)}</div>
        <div class="metric-hint">${esc(card.hint)}</div>
      </article>`
    )
    .join("");
}

function renderPlan(data) {
  const tasks = data.tasks;
  const done = tasks.filter((task) => task.status === "done").length;
  const total = tasks.length;
  const percent = total ? Math.round((done / total) * 100) : 0;

  $("#plan-sub").textContent = data.briefing;
  $("#plan-counter").textContent = `${done}/${total}`;
  $("#plan-progress").style.width = `${percent}%`;

  const list = $("#tasks");
  const empty = $("#tasks-empty");
  if (!total) {
    list.innerHTML = "";
    empty.hidden = false;
    return;
  }
  empty.hidden = true;
  list.innerHTML = tasks
    .map((task) => {
      const isDone = task.status === "done";
      const agent = AGENT_NAMES[task.agent] || "Manager";
      const priority = Number(task.priority) === 1 ? '<span class="badge high">High</span>' : "";
      return `
        <li class="task ${isDone ? "done" : ""}" data-id="${task.id}">
          <button class="check" type="button" data-action="toggle"
                  aria-label="${isDone ? "Reopen task" : "Complete task"}">${isDone ? "✓" : ""}</button>
          <div class="task-body">
            <div class="task-title">${esc(task.title)}</div>
            ${task.detail ? `<p class="task-detail">${esc(task.detail)}</p>` : ""}
            <div class="badges">
              <span class="badge cat-${esc(task.category)}">${esc(task.category_label)}</span>
              <span class="badge">${esc(agent)}</span>
              ${priority}
            </div>
          </div>
          <button class="icon-btn" type="button" data-action="delete" aria-label="Delete task">×</button>
        </li>`;
    })
    .join("");
}

function renderAgents(agents) {
  $("#agents").innerHTML = agents
    .map((agent) => {
      const isActive = agent.status === "active";
      const pill = isActive ? '<span class="pill active">Active</span>' : `<span class="pill planned">Step ${agent.step}</span>`;
      return `
        <li class="agent">
          <span class="agent-dot ${esc(agent.id)}"></span>
          <div>
            <strong>${esc(agent.name)}</strong>
            <p>${esc(agent.role)}</p>
          </div>
          ${pill}
        </li>`;
    })
    .join("");
}

function renderPipeline(pipeline, totalLeads) {
  const max = Math.max(1, ...pipeline.map((stage) => stage.count));
  $("#pipeline-total").textContent = `${totalLeads} lead${totalLeads === 1 ? "" : "s"}`;
  $("#pipeline").innerHTML = pipeline
    .map(
      (stage) => `
      <li>
        <span class="stage">${esc(stage.status)}</span>
        <span class="track"><span class="fill stage-${esc(stage.status)}" style="width:${(stage.count / max) * 100}%"></span></span>
        <span class="count">${esc(stage.count)}</span>
      </li>`
    )
    .join("");
}

function renderActivity(activity) {
  if (!activity.length) {
    $("#activity").innerHTML = '<li><p class="muted">No activity yet.</p></li>';
    return;
  }
  $("#activity").innerHTML = activity
    .map((item) => {
      const label = ACTIVITY_LABELS[item.action] || item.action.replaceAll("_", " ");
      const agent = AGENT_NAMES[item.agent] || item.agent;
      return `
        <li>
          <span class="activity-dot ${esc(item.agent)}"></span>
          <div>
            <strong>${esc(agent)} ${esc(label)}</strong>
            ${item.detail ? `<p>${esc(item.detail)}</p>` : ""}
            <time datetime="${esc(item.ts)}">${esc(shortTime(item.ts))}</time>
          </div>
        </li>`;
    })
    .join("");
}

function renderScout(stats) {
  const cards = [
    {
      label: "Pipeline",
      value: stats.total,
      hint: "leads in the database",
      tone: "",
    },
    {
      label: "Tier A",
      value: stats.tier_a,
      hint: "score 70+ · contact first",
      tone: stats.tier_a > 0 ? "good" : "",
    },
    {
      label: "Need an email",
      value: stats.missing_email,
      hint: "use Find emails",
      tone: stats.missing_email > 0 ? "alert" : "",
    },
    {
      label: "Unverified",
      value: stats.unverified,
      hint: "MX not checked yet",
      tone: stats.unverified > 0 ? "alert" : "",
    },
    {
      label: "Valid",
      value: stats.valid,
      hint: "domain accepts mail",
      tone: stats.valid > 0 ? "good" : "",
    },
    {
      label: "Invalid / risky",
      value: stats.invalid,
      hint: "fix or remove",
      tone: stats.invalid > 0 ? "alert" : "",
    },
  ];
  $("#scout-metrics").innerHTML = cards
    .map(
      (card) => `
      <article class="metric ${card.tone}">
        <div class="metric-label">${esc(card.label)}</div>
        <div class="metric-value">${esc(card.value)}</div>
        <div class="metric-hint">${esc(card.hint)}</div>
      </article>`
    )
    .join("");
}

function renderEmailStatus(status) {
  const c = status.counts || {};
  $("#email-tab-count").textContent = c.draft || 0;
  const cards = [
    {
      label: "Needs review",
      value: c.draft || 0,
      hint: "edit, approve or reject",
      tone: c.draft > 0 ? "alert" : "",
    },
    {
      label: "Approved",
      value: c.approved || 0,
      hint: "ready for the next send",
      tone: c.approved > 0 ? "good" : "",
    },
    {
      label: "Sent today",
      value: c.sent_today || 0,
      hint: `daily cap ${status.cap}`,
      tone: "",
    },
    {
      label: "Remaining today",
      value: status.remaining || 0,
      hint: status.paused ? "sending is paused" : "before the cap",
      tone: status.paused ? "alert" : "",
    },
    {
      label: "Replies",
      value: c.replies || 0,
      hint: "leads who answered",
      tone: c.replies > 0 ? "good" : "",
    },
    {
      label: "Failed",
      value: c.failed || 0,
      hint: "check the error and retry",
      tone: c.failed > 0 ? "alert" : "",
    },
  ];
  $("#email-metrics").innerHTML = cards
    .map(
      (card) => `
      <article class="metric ${card.tone}">
        <div class="metric-label">${esc(card.label)}</div>
        <div class="metric-value">${esc(card.value)}</div>
        <div class="metric-hint">${esc(card.hint)}</div>
      </article>`
    )
    .join("");

  renderEmailSetup(status);
}

function renderEmailSetup(status) {
  const pill = $("#email-config-pill");
  const box = $("#email-setup");
  const inboxLabel =
    status.inbox_mode === "imap"
      ? "IMAP ready"
      : status.inbox_mode === "pop3"
        ? "POP3 ready"
        : "IMAP/POP3 not set";
  if (status.configured) {
    const testMode = Boolean(status.local_capture);
    pill.className = `pill ${status.paused || testMode ? "planned" : "active"}`;
    pill.textContent = status.paused ? "Paused" : testMode ? "Test relay" : "Ready";
    box.innerHTML = `
      <ul class="setup-list">
        <li><span>From</span><strong>${esc(status.from_email)}</strong></li>
        <li><span>SMTP</span><strong>${esc(status.smtp_host)} · ${esc(status.security)}</strong></li>
        <li><span>Daily cap</span><strong>${esc(status.cap)}</strong></li>
        <li><span>Mailing address</span><strong>${status.mailing_address_set ? "set" : "missing"}</strong></li>
        <li><span>Unsubscribe page</span><strong>${esc(status.public_base_url || "not set")}</strong></li>
        <li><span>Reply check</span><strong>${esc(inboxLabel)}</strong></li>
      </ul>
      ${
        testMode
          ? `<div class="setup-note test-mode">
              <strong>Local capture mode</strong>
              <p>Messages go to the Mailpit inbox on this computer, not to the internet. Use this to test drafts, approval and replies safely.</p>
              <p><a href="http://127.0.0.1:8025" target="_blank" rel="noreferrer">Open the test inbox</a></p>
            </div>`
          : ""
      }`;
  } else {
    pill.className = "pill planned";
    pill.textContent = "Setup needed";
    const missing = (status.missing || [])
      .map((key) => `<code>${esc(key)}</code>`)
      .join(" ");
    box.innerHTML = `
      <div class="setup-note">
        <strong>Drafts and approvals work now. Sending unlocks when SMTP is configured.</strong>
        <p>Add these to <code>.env</code>: ${missing}</p>
        <p>Need a free mailbox? Create one at
          <a href="https://mailhubz.com/signup" target="_blank" rel="noreferrer">mailhubz.com</a>
          (no card, IMAP + SMTP), then run <code>python3 app.py email-test</code>.</p>
        <p>Until then, copy an approved email out of the queue and send it yourself.</p>
        <p>For a safe local test inbox, run <code>./scripts/run-local-mail.sh</code>.</p>
      </div>`;
  }

  const pauseButton = $("#pause-btn");
  pauseButton.hidden = !status.configured;
  pauseButton.textContent = status.paused ? "Resume sending" : "Pause sending";
  pauseButton.dataset.paused = status.paused ? "1" : "0";

  const approved = status.counts?.approved || 0;
  const sendButton = $("#send-drafts-btn");
  sendButton.disabled = approved === 0 || status.paused;
  sendButton.textContent = approved
    ? `Send approved (${approved})`
    : "Send approved";
}

function renderDrafts(drafts) {
  const list = $("#drafts");
  const empty = $("#drafts-empty");
  $("#draft-count").textContent = `${drafts.length} email${drafts.length === 1 ? "" : "s"}`;
  if (!drafts.length) {
    list.innerHTML = "";
    empty.hidden = false;
    return;
  }
  empty.hidden = true;

  list.innerHTML = drafts
    .map((draft) => {
      const status = draft.status || "draft";
      const stepLabel = DRAFT_STEPS[draft.sequence_step] || `Step ${draft.sequence_step}`;
      const to = [draft.contact_name, draft.company].filter(Boolean).join(" · ") || draft.to_email;
      const preview = String(draft.body || "").replace(/\s+/g, " ").trim();
      const warnings = (draft.warnings || [])
        .map((warning) => `<li>${esc(warning)}</li>`)
        .join("");
      const actions = [];
      if (["draft", "failed"].includes(status)) {
        actions.push(`<button class="mini-btn" type="button" data-action="edit-draft">Edit</button>`);
        actions.push(`<button class="mini-btn approve" type="button" data-action="approve-draft">Approve</button>`);
        actions.push(`<button class="mini-btn danger" type="button" data-action="cancel-draft">Reject</button>`);
      }
      if (status === "approved") {
        actions.push(`<button class="mini-btn" type="button" data-action="edit-draft">Edit</button>`);
        actions.push(`<button class="mini-btn" type="button" data-action="unapprove-draft">Back to review</button>`);
        actions.push(`<button class="mini-btn danger" type="button" data-action="cancel-draft">Reject</button>`);
      }
      if (status === "canceled") {
        actions.push(`<button class="mini-btn" type="button" data-action="edit-draft">Edit</button>`);
        actions.push(`<button class="mini-btn" type="button" data-action="unapprove-draft">Restore to review</button>`);
      }
      if (status !== "sending") {
        actions.push(`<button class="mini-btn danger" type="button" data-action="delete-draft">Delete</button>`);
      }
      const notes = [];
      if (status === "sent" && draft.sent_at) {
        notes.push(`<p class="draft-note">Sent ${esc(shortTime(draft.sent_at))}${draft.message_id ? ` · ${esc(draft.message_id)}` : ""}</p>`);
      }
      if (draft.error) {
        notes.push(`<p class="draft-error">${esc(draft.error)}</p>`);
      }
      return `
        <article class="draft-card" data-id="${draft.id}">
          <div class="draft-head">
            <div>
              <span class="draft-step">Step ${esc(draft.sequence_step)} · ${esc(stepLabel)}</span>
              <h3>${esc(draft.subject)}</h3>
              <p class="draft-meta">
                To ${esc(to)} &lt;${esc(draft.to_email)}&gt;
                ${draft.tier ? ` · Tier ${esc(draft.tier)} (${esc(draft.score ?? 0)})` : ""}
                ${draft.country ? ` · ${esc(draft.country)}` : ""}
              </p>
            </div>
            <span class="draft-state ${esc(status)}">${esc(DRAFT_STATUS_LABELS[status] || status)}</span>
          </div>
          <p class="draft-preview">${esc(preview.slice(0, 300))}${preview.length > 300 ? "…" : ""}</p>
          ${warnings ? `<ul class="draft-warnings">${warnings}</ul>` : ""}
          ${notes.join("")}
          <div class="draft-actions">${actions.join("")}</div>
        </article>`;
    })
    .join("");
}


/* ---------- social ---------- */

const POST_STATUS_LABELS = { draft:"Draft", approved:"Approved", scheduled:"Scheduled", posted:"Posted", canceled:"Canceled" };

function renderSocialStatus(status) {
  const counts = status.counts || {};
  const items = [
    { label:"Drafts", value:counts.draft||0, hint:"need review" },
    { label:"Approved", value:counts.approved||0, hint:"ready to post" },
    { label:"Scheduled", value:counts.scheduled||0, hint:"planned" },
    { label:"Posted (7d)", value:counts.posted_7d||0, hint:"manual/API later" },
  ];
  $("#social-metrics").innerHTML = items.map(item => `
    <article class="metric">
      <span class="metric-label">${esc(item.label)}</span>
      <strong>${esc(item.value)}</strong>
      <small>${esc(item.hint)}</small>
    </article>`).join("");
  $("#poster-name").textContent = status.poster_name || "salesatintlogistics";
  $("#poster-image").src = status.poster_url || "/static/assets/salesatintlogistics-poster.jpeg";
}

function renderPosts(posts) {
  const list = $("#posts");
  const empty = $("#posts-empty");
  $("#social-count").textContent = `${posts.length} post${posts.length===1?"":"s"}`;
  if (!posts.length) { list.innerHTML = ""; empty.hidden = false; return; }
  empty.hidden = true;
  list.innerHTML = posts.map(post => {
    const status = post.status || "draft";
    const preview = String(post.body || "").replace(/\s+/g, " ").trim();
    const warnings = (post.warnings || []).map(w => `<li>${esc(w)}</li>`).join("");
    const actions = [];
    if (["draft","canceled"].includes(status)) actions.push(`<button class="mini-btn approve" type="button" data-action="approve-post" data-id="${post.id}">Approve</button>`);
    if (status === "approved") actions.push(`<button class="mini-btn" type="button" data-action="schedule-post" data-id="${post.id}">Mark scheduled</button>`);
    if (["approved","scheduled"].includes(status)) actions.push(`<button class="mini-btn" type="button" data-action="post-post" data-id="${post.id}">Mark posted</button>`);
    if (status !== "draft") actions.push(`<button class="mini-btn" type="button" data-action="draft-post" data-id="${post.id}">Back to draft</button>`);
    actions.push(`<button class="mini-btn" type="button" data-action="copy-post" data-id="${post.id}">Copy text</button>`);
    actions.push(`<button class="mini-btn" type="button" data-action="edit-post" data-id="${post.id}">Edit</button>`);
    actions.push(`<button class="mini-btn danger" type="button" data-action="delete-post" data-id="${post.id}">Delete</button>`);
    return `
      <article class="draft-card post-card" data-id="${post.id}">
        <div class="draft-head">
          <div>
            <span class="draft-step">${esc(post.platform)} · ${esc(post.scheduled_for || "unscheduled")}</span>
            <h3>${esc((post.body || "").split("\n").find(Boolean) || post.platform + " post")}</h3>
            <p class="draft-meta">${esc(post.char_count || 0)} chars · ${esc(post.hashtag_count || 0)} hashtags${post.published_at ? ` · posted ${esc(shortTime(post.published_at))}` : ""}</p>
          </div>
          <span class="draft-state ${esc(status)}">${esc(POST_STATUS_LABELS[status] || status)}</span>
        </div>
        <p class="draft-preview">${esc(preview.slice(0, 320))}${preview.length>320?"…":""}</p>
        ${post.media_note ? `<p class="draft-note"><strong>Media:</strong> ${esc(post.media_note)}</p>` : ""}
        ${warnings ? `<ul class="draft-warnings">${warnings}</ul>` : ""}
        <div class="draft-actions">${actions.join("")}</div>
      </article>`;
  }).join("");
}

async function loadSocial() {
  const params = new URLSearchParams();
  if (state.postFilter) params.set("status", state.postFilter);
  if (state.postPlatform) params.set("platform", state.postPlatform);
  try {
    const data = await api(`/api/social?${params.toString()}`);
    state.posts = data.posts || [];
    state.socialStatus = data.status;
    renderSocialStatus(data.status);
    renderPosts(state.posts);
    $("#social-tab-count").textContent = data.status?.counts?.draft || 0;
  } catch (error) {
    showToast(error.message || "Could not load social posts.", true);
  }
}

async function generateSocial() {
  const button = $("#generate-social-btn");
  try {
    await withBusy(button, "Generating…", async () => {
      const data = await api("/api/social/generate", { method:"POST", body: JSON.stringify({}) });
      const r = data.result || {};
      showToast(r.created ? `Generated ${r.created} post${r.created===1?"":"s"} for review.` : "Posts for today already exist.", r.created===0);
    });
    await loadSocial();
    await load();
  } catch (error) {
    showToast(error.message, true);
  }
}

function openPostDialog(post) {
  $("#post-id").value = post?.id || "";
  $("#post-dialog-title").textContent = post?.id ? `Edit ${post.platform} post` : "New post";
  $("#post-dialog-hint").textContent = post?.id ? `#${post.id} · ${post.status}` : "Create a manual draft for the queue.";
  $("#post-platform").value = post?.platform || "LinkedIn";
  $("#post-scheduled").value = post?.scheduled_for || new Date().toISOString().slice(0,10);
  $("#post-body").value = post?.body || "";
  $("#post-hashtags").value = post?.hashtags || "";
  $("#post-media-note").value = post?.media_note || "";
  $("#post-dialog-warnings").hidden = true;
  $("#post-dialog-warnings").innerHTML = "";
  $("#post-dialog").showModal();
}

async function savePost(approve) {
  const id = $("#post-id").value.trim();
  const payload = {
    platform: $("#post-platform").value,
    scheduled_for: $("#post-scheduled").value,
    body: $("#post-body").value,
    hashtags: $("#post-hashtags").value,
    media_note: $("#post-media-note").value,
  };
  if (approve) payload.action = "approve";
  const path = id ? `/api/social/${id}` : "/api/social";
  const method = id ? "PATCH" : "POST";
  const data = await api(path, { method, body: JSON.stringify(payload) });
  if (approve && !id && data.post?.id) {
    await api(`/api/social/${data.post.id}`, { method:"PATCH", body: JSON.stringify({ action:"approve" }) });
  }
  $("#post-dialog").close();
  showToast(approve ? "Post saved and approved." : "Post saved.");
  await loadSocial();
  await load();
}

async function handlePostAction(button) {
  const id = button.dataset.id;
  const action = button.dataset.action;
  const post = state.posts.find(p => String(p.id) === String(id));
  try {
    if (action === "edit-post") { if (post) openPostDialog(post); return; }
    if (action === "copy-post") {
      const text = post ? `${post.body}\n\n${post.hashtags || ""}`.trim() : "";
      await navigator.clipboard.writeText(text);
      showToast("Post text copied.");
      return;
    }
    if (action === "delete-post") {
      if (!window.confirm("Delete this post?")) return;
      await api(`/api/social/${id}`, { method:"DELETE" });
      showToast("Post deleted.");
    } else {
      const map = {"approve-post":"approve","schedule-post":"schedule","post-post":"post","draft-post":"draft"};
      await api(`/api/social/${id}`, { method:"PATCH", body: JSON.stringify({ action: map[action] }) });
      showToast("Post updated.");
    }
    await loadSocial();
    await load();
  } catch (error) {
    showToast(error.message || "Action failed.", true);
  }
}

function renderReplies(replies) {
  $("#reply-count").textContent = replies.length
    ? `${replies.length} recent`
    : "";
  if (!replies.length) {
    $("#email-replies").innerHTML = '<li class="muted">No replies detected yet.</li>';
    return;
  }
  $("#email-replies").innerHTML = replies
    .map(
      (reply) => `
      <li>
        <strong>${esc(reply.company || reply.from_email)}</strong>
        <p>${esc(reply.subject || "(no subject)")}</p>
        <time datetime="${esc(reply.created_at)}">${esc(shortTime(reply.created_at))}</time>
      </li>`
    )
    .join("");
}

function renderLeads(leads) {
  const body = $("#leads-body");
  const empty = $("#leads-empty");
  if (!leads.length) {
    body.innerHTML = "";
    empty.hidden = false;
    return;
  }
  empty.hidden = true;
  body.innerHTML = leads
    .map((lead) => {
      const tier = lead.tier || "C";
      const status = LEAD_STATUSES.includes(lead.status) ? lead.status : "new";
      const emailState = lead.email_status || "missing";
      const site = lead.website
        ? `<a href="https://${esc(lead.website)}" target="_blank" rel="noreferrer">${esc(lead.company)}</a>`
        : esc(lead.company);
      const contact = [lead.contact_name, lead.role].filter(Boolean).join(" · ");
      const emailCell = lead.email
        ? `<span class="lead-email">${esc(lead.email)}</span>
           <span class="email-state ${esc(emailState)}">${esc(emailState)}</span>
           ${lead.email_check ? `<span class="lead-detail">${esc(lead.email_check)}</span>` : ""}`
        : `<span class="email-state missing">no email</span>
           ${lead.email_check ? `<span class="lead-detail">${esc(lead.email_check)}</span>` : ""}`;
      const statusOptions = LEAD_STATUSES.map(
        (value) => `<option value="${value}" ${value === status ? "selected" : ""}>${value}</option>`
      ).join("");
      const findButton =
        !lead.email && lead.website
          ? `<button class="mini-btn" type="button" data-action="enrich" data-id="${lead.id}">Find email</button>`
          : "";
      return `
        <tr data-id="${lead.id}">
          <td>
            <span class="lead-company">${site}</span>
            ${contact ? `<span class="lead-contact">${esc(contact)}</span>` : ""}
          </td>
          <td>${esc(lead.country || "—")}</td>
          <td>${esc(TRADE_LABELS[lead.trade_type] || lead.trade_type || "—")}</td>
          <td>
            <span class="tier tier-${esc(tier)}">${esc(tier)}</span>
            <span class="tier-score">${esc(lead.score ?? 0)}</span>
          </td>
          <td>${emailCell}</td>
          <td>
            <select class="lead-status" data-action="status" data-id="${lead.id}" aria-label="Lead status">
              ${statusOptions}
            </select>
          </td>
          <td>
            <div class="row-actions">
              <button class="mini-btn" type="button" data-action="verify" data-id="${lead.id}">Verify</button>
              ${findButton}
              <button class="mini-btn danger" type="button" data-action="delete-lead" data-id="${lead.id}">Delete</button>
            </div>
          </td>
        </tr>`;
    })
    .join("");
}

function render(data) {
  $("#today-label").textContent = data.date_label;
  const planTime = data.settings.plan_time || "08:00";
  const digestTime = data.settings.digest_time || "18:00";
  $("#schedule-label").textContent = `Plan ${planTime} · Digest ${digestTime}`;
  document.title = `SalesTC Sales OS — ${data.date_label}`;

  renderMetrics(data);
  renderPlan(data);
  renderAgents(data.agents);
  renderPipeline(data.pipeline, data.metrics.leads_total);
  renderActivity(data.activity);

  $("#leads-tab-count").textContent = data.metrics.leads_total;
  $("#email-tab-count").textContent = data.metrics.drafts_pending ?? 0;
  $("#social-tab-count").textContent = data.metrics.social_drafts ?? 0;
  if (data.scout) {
    state.scout = data.scout;
    renderScout(data.scout);
  }
}

/* ---------- actions ---------- */

async function load() {
  try {
    state.data = await api("/api/overview");
    render(state.data);
  } catch (error) {
    showToast(error.message || "Could not reach the sales OS.", true);
  }
}

async function loadLeads() {
  const params = new URLSearchParams();
  const q = $("#lead-search").value.trim();
  if (q) params.set("q", q);
  if ($("#lead-tier").value) params.set("tier", $("#lead-tier").value);
  if ($("#lead-status").value) params.set("status", $("#lead-status").value);
  try {
    const data = await api(`/api/leads?${params.toString()}`);
    state.leads = data.leads;
    state.scout = data.stats;
    renderLeads(data.leads);
    renderScout(data.stats);
    $("#leads-tab-count").textContent = data.stats.total;
  } catch (error) {
    showToast(error.message || "Could not load leads.", true);
  }
}

async function loadEmail() {
  const params = new URLSearchParams();
  if (state.draftFilter) params.set("status", state.draftFilter);
  try {
    const [data, replies] = await Promise.all([
      api(`/api/drafts?${params.toString()}`),
      api("/api/email/replies"),
    ]);
    state.drafts = data.drafts || [];
    state.emailStatus = data.status;
    state.replies = replies.replies || [];
    renderEmailStatus(data.status);
    renderDrafts(state.drafts);
    renderReplies(state.replies);
  } catch (error) {
    showToast(error.message || "Could not load the email queue.", true);
  }
}

async function refreshAll() {
  await load();
  if (state.view === "leads") await loadLeads();
  if (state.view === "email") await loadEmail();
  if (state.view === "social") await loadSocial();
}

function setView(view) {
  state.view = view;
  document.querySelectorAll(".tab").forEach((tab) => {
    tab.classList.toggle("active", tab.dataset.view === view);
  });
  $("#view-today").hidden = view !== "today";
  $("#view-leads").hidden = view !== "leads";
  $("#view-email").hidden = view !== "email";
  $("#view-social").hidden = view !== "social";
  if (view === "leads") loadLeads();
  if (view === "email") loadEmail();
  if (view === "social") loadSocial();
}

/* ---------- lead actions ---------- */

async function verifyLead(button) {
  const id = button.dataset.id;
  try {
    await withBusy(button, "Checking…", async () => {
      const data = await api(`/api/leads/${id}/verify`, { method: "POST" });
      const isBad = data.status === "invalid" || data.status === "risky" || data.status === "suppressed";
      showToast(`${data.lead.company}: ${data.status} — ${data.detail}`, isBad);
    });
    await refreshAll();
  } catch (error) {
    showToast(error.message, true);
  }
}

async function enrichLead(button) {
  const id = button.dataset.id;
  try {
    await withBusy(button, "Checking site…", async () => {
      const data = await api(`/api/leads/${id}/enrich`, { method: "POST" });
      if (data.found) {
        showToast(`Found ${data.email} on ${data.lead.company}'s website (${data.status}).`);
      } else {
        showToast(data.detail || "No public email found on the website.", true);
      }
    });
    await refreshAll();
  } catch (error) {
    showToast(error.message, true);
    button.disabled = false;
  }
}

async function deleteLead(button) {
  const id = button.dataset.id;
  const row = button.closest("tr");
  const company = $(".lead-company", row)?.textContent?.trim() || "this lead";
  if (!window.confirm(`Delete “${company}”? This does not add them to the suppression list.`)) return;
  try {
    await withBusy(button, "Deleting…", () => api(`/api/leads/${id}`, { method: "DELETE" }));
    showToast("Lead deleted.");
    await refreshAll();
  } catch (error) {
    showToast(error.message, true);
  }
}

async function changeLeadStatus(select) {
  const id = select.dataset.id;
  select.disabled = true;
  try {
    const data = await api(`/api/leads/${id}`, {
      method: "PATCH",
      body: JSON.stringify({ status: select.value }),
    });
    if (select.value === "unsubscribed") {
      showToast(`${data.lead.company} marked unsubscribed and added to suppression.`);
    } else {
      showToast(`${data.lead.company} → ${data.lead.status}.`);
    }
    await refreshAll();
  } catch (error) {
    showToast(error.message, true);
    select.disabled = false;
  }
}

async function bulkVerify() {
  const button = $("#verify-btn");
  try {
    await withBusy(button, "Verifying…", async () => {
      const data = await api("/api/leads/verify", {
        method: "POST",
        body: JSON.stringify({ limit: 25 }),
      });
      const checked = data.checked || 0;
      showToast(
        checked
          ? `Checked ${checked}: ${data.valid || 0} valid, ${data.invalid || 0} invalid, ${data.risky || 0} risky, ${data.unknown || 0} unknown.`
          : "No unverified emails to check.",
        !checked || (data.invalid || 0) > 0
      );
    });
    await refreshAll();
  } catch (error) {
    showToast(error.message, true);
  }
}

async function bulkEnrich() {
  const button = $("#enrich-btn");
  try {
    await withBusy(button, "Checking sites…", async () => {
      const data = await api("/api/leads/enrich", {
        method: "POST",
        body: JSON.stringify({ limit: 3 }),
      });
      showToast(
        data.checked
          ? `Checked ${data.checked} website${data.checked === 1 ? "" : "s"}; found ${data.found} email${data.found === 1 ? "" : "s"}.`
          : "No leads with a website are waiting for an email.",
        !data.checked || data.found === 0
      );
    });
    await refreshAll();
  } catch (error) {
    showToast(error.message, true);
  }
}

/* ---------- email actions ---------- */

async function refreshEmail() {
  await loadEmail();
  await load();
}

async function generateDrafts() {
  const button = $("#generate-drafts-btn");
  try {
    await withBusy(button, "Writing…", async () => {
      const data = await api("/api/drafts/generate", {
        method: "POST",
        body: JSON.stringify({ limit: 10 }),
      });
      const result = data.result;
      showToast(
        result.created
          ? `${result.created} draft${result.created === 1 ? "" : "s"} prepared for review.`
          : "No eligible leads need a draft right now.",
        result.created === 0
      );
    });
    await refreshEmail();
  } catch (error) {
    showToast(error.message, true);
  }
}

async function sendApproved() {
  const status = state.emailStatus;
  const approved = status?.counts?.approved || 0;
  if (!approved) {
    showToast("There are no approved emails to send.", true);
    return;
  }
  if (status.paused) {
    showToast("Sending is paused. Resume sending first.", true);
    return;
  }
  const remaining = status.remaining ?? 0;
  const count = Math.min(approved, remaining);
  if (count === 0) {
    showToast(`Daily cap of ${status.cap} reached. Nothing sent.`, true);
    return;
  }
  if (
    !window.confirm(
      `Send ${count} approved email${count === 1 ? "" : "s"} now?\n\n` +
        `Remaining today after this: ${remaining - count}.` +
        (status.local_capture
          ? "\n\nLocal capture mode: these go to the Mailpit test inbox, not the internet."
          : "")
    )
  ) {
    return;
  }
  const button = $("#send-drafts-btn");
  try {
    await withBusy(button, "Sending…", async () => {
      const data = await api("/api/drafts/send", {
        method: "POST",
        body: JSON.stringify({ limit: count }),
      });
      const r = data.result;
      const bits = [`${r.sent} sent`];
      if (r.failed) bits.push(`${r.failed} failed`);
      if (r.skipped) bits.push(`${r.skipped} skipped`);
      showToast(bits.join(" · ") + ".", r.failed > 0);
      if (r.error) showToast(r.error, true);
    });
    await refreshEmail();
  } catch (error) {
    showToast(error.message, true);
  }
}

async function checkReplies() {
  const button = $("#replies-btn");
  try {
    await withBusy(button, "Checking inbox…", async () => {
      const data = await api("/api/email/check-replies", { method: "POST" });
      const r = data.result;
      showToast(
        r.checked
          ? `Read ${r.checked} new message${r.checked === 1 ? "" : "s"}; ${r.matched} matched a lead.`
          : "No new replies found.",
        r.checked > 0 && r.matched === 0
      );
    });
    await refreshEmail();
  } catch (error) {
    showToast(error.message, true);
  }
}

async function togglePause() {
  const button = $("#pause-btn");
  const paused = button.dataset.paused === "1";
  try {
    await withBusy(button, paused ? "Resuming…" : "Pausing…", async () => {
      const data = await api("/api/email/pause", {
        method: "POST",
        body: JSON.stringify({ paused: !paused }),
      });
      showToast(data.status.paused ? "Outbound sending paused." : "Outbound sending resumed.");
    });
    await refreshEmail();
  } catch (error) {
    showToast(error.message, true);
  }
}

async function checkAuth() {
  const button = $("#auth-btn");
  const box = $("#auth-result");
  try {
    await withBusy(button, "Checking DNS…", async () => {
      const auth = await api("/api/email/auth");
      const chip = (label, ok, value) => `
        <div class="auth-chip ${ok ? "ok" : "bad"}">
          <span>${esc(label)}</span>
          <strong>${ok ? "found" : "missing"}</strong>
          ${value ? `<code>${esc(String(value).slice(0, 110))}</code>` : ""}
        </div>`;
      box.innerHTML = `
        <div class="auth-grid">
          ${chip("SPF", auth.spf_ok, auth.spf)}
          ${chip("DKIM", auth.dkim_ok, auth.dkim)}
          ${chip("DMARC", auth.dmarc_ok, auth.dmarc)}
        </div>
        <p class="auth-advice">${esc((auth.advice || [])[0] || "")}</p>`;
      box.hidden = false;
      showToast(
        auth.spf_ok && auth.dmarc_ok
          ? `DNS looks ready for ${auth.domain}.`
          : `Some DNS records are missing for ${auth.domain}.`,
        !(auth.spf_ok && auth.dmarc_ok)
      );
    });
  } catch (error) {
    showToast(error.message, true);
  }
}

async function approveDraft(button) {
  const id = button.closest(".draft-card")?.dataset.id;
  if (!id) return;
  try {
    await withBusy(button, "Approving…", async () => {
      await api(`/api/drafts/${id}`, {
        method: "PATCH",
        body: JSON.stringify({ status: "approved" }),
      });
      showToast("Draft approved. It will send on the next batch.");
    });
    await refreshEmail();
  } catch (error) {
    showToast(error.message, true);
  }
}

async function unapproveDraft(button) {
  const id = button.closest(".draft-card")?.dataset.id;
  if (!id) return;
  try {
    await withBusy(button, "Moving…", async () => {
      await api(`/api/drafts/${id}`, {
        method: "PATCH",
        body: JSON.stringify({ status: "draft" }),
      });
      showToast("Moved back to review.");
    });
    await refreshEmail();
  } catch (error) {
    showToast(error.message, true);
  }
}

async function cancelDraft(button) {
  const id = button.closest(".draft-card")?.dataset.id;
  if (!id) return;
  if (!window.confirm("Reject this draft? It will not be sent.")) return;
  try {
    await withBusy(button, "Rejecting…", async () => {
      await api(`/api/drafts/${id}`, {
        method: "PATCH",
        body: JSON.stringify({ status: "canceled" }),
      });
      showToast("Draft rejected.");
    });
    await refreshEmail();
  } catch (error) {
    showToast(error.message, true);
  }
}

async function deleteDraft(button) {
  const id = button.closest(".draft-card")?.dataset.id;
  if (!id) return;
  if (!window.confirm("Delete this draft permanently?")) return;
  try {
    await withBusy(button, "Deleting…", async () => {
      await api(`/api/drafts/${id}`, { method: "DELETE" });
      showToast("Draft deleted.");
    });
    await refreshEmail();
  } catch (error) {
    showToast(error.message, true);
  }
}

function openDraftDialog(button) {
  const id = button.closest(".draft-card")?.dataset.id;
  const draft = state.drafts.find((item) => String(item.id) === String(id));
  if (!draft) return;
  $("#draft-id").value = draft.id;
  $("#draft-dialog-title").textContent = `${DRAFT_STATUS_LABELS[draft.status] || "Draft"} — ${draft.company || draft.to_email}`;
  const step = DRAFT_STEPS[draft.sequence_step] || `Step ${draft.sequence_step}`;
  const contact = [draft.contact_name, draft.company].filter(Boolean).join(" · ");
  $("#draft-to").textContent = `${step} · To ${contact || draft.to_email} <${draft.to_email}>`;
  $("#draft-subject").value = draft.subject || "";
  $("#draft-body").value = draft.body || "";
  const warnings = draft.warnings || [];
  const box = $("#draft-dialog-warnings");
  box.innerHTML = warnings.map((warning) => `<span>${esc(warning)}</span>`).join("");
  box.hidden = warnings.length === 0;
  $("#draft-dialog").showModal();
}

async function saveDraft(event, approve = false) {
  event.preventDefault();
  const id = $("#draft-id").value;
  if (!id) return;
  const button = approve ? $("#draft-approve-btn") : $("#draft-save-btn");
  const payload = {
    subject: $("#draft-subject").value.trim(),
    body: $("#draft-body").value.trim(),
  };
  if (approve) payload.status = "approved";
  try {
    await withBusy(button, approve ? "Approving…" : "Saving…", async () => {
      const data = await api(`/api/drafts/${id}`, {
        method: "PATCH",
        body: JSON.stringify(payload),
      });
      showToast(
        data.draft.status === "approved"
          ? "Draft approved. It will send on the next batch."
          : "Draft saved and returned to review."
      );
      $("#draft-dialog").close();
    });
    await refreshEmail();
  } catch (error) {
    showToast(error.message, true);
  }
}

/* ---------- CSV import ---------- */

function openImport() {
  $("#import-text").value = "";
  $("#import-source").value = "";
  $("#import-file").value = "";
  $("#import-summary").hidden = true;
  $("#import-preview-wrap").hidden = true;
  $("#import-preview").innerHTML = "";
  $("#import-summary").innerHTML = "";
  $("#import-confirm").disabled = true;
  state.importCsv = "";
  state.importFilename = "";
  $("#import-dialog").showModal();
}

async function pickFile() {
  const file = $("#import-file").files?.[0];
  if (!file) return;
  if (file.size > 2_000_000) {
    showToast("That file is larger than 2 MB. Split it first.", true);
    return;
  }
  try {
    $("#import-text").value = await file.text();
    state.importFilename = file.name;
    showToast(`Loaded ${file.name}. Preview to check the rows.`);
  } catch (error) {
    showToast("Could not read that file.", true);
  }
}

async function previewImport() {
  const csvText = $("#import-text").value.trim();
  if (!csvText) {
    showToast("Paste CSV rows or choose a CSV file first.", true);
    return;
  }
  const button = $("#preview-btn");
  try {
    await withBusy(button, "Checking…", async () => {
      const data = await api("/api/leads/import/preview", {
        method: "POST",
        body: JSON.stringify({ csv_text: csvText }),
      });
      state.importCsv = csvText;
      const s = data.summary;
      $("#import-summary").innerHTML = `
        <span>${esc(s.rows)} row${s.rows === 1 ? "" : "s"} read</span>
        <span class="ok">${esc(s.new)} new</span>
        <span class="dup">${esc(s.duplicate)} duplicate${s.duplicate === 1 ? "" : "s"}</span>
        <span class="bad">${esc(s.invalid)} invalid</span>`;
      $("#import-summary").hidden = false;
      $("#import-preview").innerHTML = data.rows
        .map(
          (row) => `
          <tr>
            <td>${esc(row.row)}</td>
            <td>${esc(row.company || "—")}</td>
            <td>${esc(row.email || "—")}</td>
            <td><span class="result-label ${esc(row.action)}">${esc(row.action)}</span>
              ${row.reason ? `<span class="lead-detail">${esc(row.reason)}</span>` : ""}</td>
            <td>${esc(row.score)} ${esc(row.tier)}</td>
          </tr>`
        )
        .join("");
      $("#import-preview-wrap").hidden = !data.rows.length;
      $("#import-confirm").disabled = s.new === 0;
      showToast(
        s.new
          ? `${s.new} new lead${s.new === 1 ? "" : "s"} ready to import.`
          : "No new rows to import — everything is duplicate or invalid.",
        s.new === 0
      );
    });
  } catch (error) {
    showToast(error.message, true);
  }
}

async function confirmImport() {
  const button = $("#import-confirm");
  if (!state.importCsv) {
    showToast("Preview the CSV first.", true);
    return;
  }
  try {
    await withBusy(button, "Importing…", async () => {
      const data = await api("/api/leads/import", {
        method: "POST",
        body: JSON.stringify({
          csv_text: state.importCsv,
          source: $("#import-source").value.trim() || "CSV import",
          filename: state.importFilename || null,
        }),
      });
      const r = data.result;
      showToast(
        `${r.imported} lead${r.imported === 1 ? "" : "s"} imported` +
          (r.duplicates ? `, ${r.duplicates} duplicate${r.duplicates === 1 ? "" : "s"} skipped` : "") +
          (r.invalid ? `, ${r.invalid} invalid row${r.invalid === 1 ? "" : "s"}` : "") +
          "."
      );
      $("#import-dialog").close();
      await refreshAll();
    });
  } catch (error) {
    showToast(error.message, true);
  }
}

/* ---------- manual lead ---------- */

async function addLead(event) {
  event.preventDefault();
  const form = event.currentTarget;
  const button = form.querySelector("button[type=submit]");
  const payload = Object.fromEntries(new FormData(form).entries());
  try {
    await withBusy(button, "Adding…", async () => {
      const data = await api("/api/leads", {
        method: "POST",
        body: JSON.stringify(payload),
      });
      showToast(
        `${data.lead.company} added — tier ${data.lead.tier} (${data.lead.score}/100).`
      );
      form.reset();
      $("#lead-dialog").close();
      await refreshAll();
    });
  } catch (error) {
    showToast(error.message, true);
  }
}

async function runPlan() {
  if (state.busy) return;
  state.busy = true;
  const button = $("#plan-btn");
  try {
    const data = await withBusy(button, "Planning…", () => api("/api/plan/run", { method: "POST" }));
    const created = data.result?.created ?? 0;
    showToast(created ? `${created} task${created === 1 ? "" : "s"} added to today's plan.` : "Today's plan is already up to date.");
    state.data = data.overview;
    render(state.data);
  } catch (error) {
    showToast(error.message, true);
  } finally {
    state.busy = false;
  }
}

function openDigest(report) {
  $("#digest-title").textContent = `Daily digest — ${report.label || report.date}`;
  $("#digest-summary").textContent = report.summary || "No summary available.";
  $("#digest-highlights").innerHTML = (report.highlights || [])
    .map((line) => `<li>${esc(line)}</li>`)
    .join("");
  const m = report.metrics || {};
  const chips = [
    `${m.tasks_done ?? 0}/${m.tasks_total ?? 0} tasks`,
    `${m.new_leads ?? 0} new leads`,
    `${m.drafts_pending ?? 0} drafts pending`,
    `${m.emails_sent_7d ?? 0} emails (7d)`,
    `${m.replies ?? 0} replies`,
  ];
  $("#digest-metrics").innerHTML = chips.map((chip) => `<span>${esc(chip)}</span>`).join("");
  const dialog = $("#digest-dialog");
  if (typeof dialog.showModal === "function") dialog.showModal();
  else dialog.setAttribute("open", "");
}

async function runDigest() {
  if (state.busy) return;
  state.busy = true;
  const button = $("#digest-btn");
  try {
    const data = await withBusy(button, "Writing…", () => api("/api/digest/run", { method: "POST" }));
    openDigest(data.report);
    await load();
  } catch (error) {
    showToast(error.message, true);
  } finally {
    state.busy = false;
  }
}

async function toggleTask(button) {
  const row = button.closest(".task");
  const id = row.dataset.id;
  const nextStatus = row.classList.contains("done") ? "open" : "done";
  button.disabled = true;
  try {
    await api(`/api/tasks/${id}`, {
      method: "PATCH",
      body: JSON.stringify({ status: nextStatus }),
    });
    await load();
  } catch (error) {
    showToast(error.message, true);
  } finally {
    button.disabled = false;
  }
}

async function deleteTask(button) {
  const row = button.closest(".task");
  const id = row.dataset.id;
  const title = $(".task-title", row)?.textContent || "this task";
  if (!window.confirm(`Delete “${title}”?`)) return;
  button.disabled = true;
  try {
    await api(`/api/tasks/${id}`, { method: "DELETE" });
    showToast("Task deleted.");
    await load();
  } catch (error) {
    showToast(error.message, true);
    button.disabled = false;
  }
}

async function addTask(event) {
  event.preventDefault();
  const titleInput = $("#task-title");
  const title = titleInput.value.trim();
  if (!title) return;
  const button = event.submitter || $("#task-form button[type=submit]");
  try {
    await withBusy(button, "Adding…", () =>
      api("/api/tasks", {
        method: "POST",
        body: JSON.stringify({
          title,
          category: $("#task-category").value,
          priority: Number($("#task-priority").value),
        }),
      })
    );
    titleInput.value = "";
    titleInput.focus();
    showToast("Task added.");
    await load();
  } catch (error) {
    showToast(error.message, true);
  }
}

/* ---------- events ---------- */

$("#plan-btn").addEventListener("click", runPlan);
$("#digest-btn").addEventListener("click", runDigest);
$("#task-form").addEventListener("submit", addTask);

document.querySelectorAll(".tab").forEach((tab) => {
  tab.addEventListener("click", () => setView(tab.dataset.view));
});

$("#leads-body").addEventListener("click", (event) => {
  const actionButton = event.target.closest("[data-action]");
  if (!actionButton) return;
  const action = actionButton.dataset.action;
  if (action === "verify") verifyLead(actionButton);
  if (action === "enrich") enrichLead(actionButton);
  if (action === "delete-lead") deleteLead(actionButton);
});

$("#leads-body").addEventListener("change", (event) => {
  const select = event.target.closest("[data-action=status]");
  if (select) changeLeadStatus(select);
});

let searchTimer = null;
$("#lead-search").addEventListener("input", () => {
  clearTimeout(searchTimer);
  searchTimer = setTimeout(loadLeads, 250);
});
$("#lead-tier").addEventListener("change", loadLeads);
$("#lead-status").addEventListener("change", loadLeads);
$("#verify-btn").addEventListener("click", bulkVerify);
$("#enrich-btn").addEventListener("click", bulkEnrich);

$("#drafts").addEventListener("click", (event) => {
  const actionButton = event.target.closest("[data-action]");
  if (!actionButton) return;
  const action = actionButton.dataset.action;
  if (action === "edit-draft") openDraftDialog(actionButton);
  if (action === "approve-draft") approveDraft(actionButton);
  if (action === "unapprove-draft") unapproveDraft(actionButton);
  if (action === "cancel-draft") cancelDraft(actionButton);
  if (action === "delete-draft") deleteDraft(actionButton);
});
$("#draft-status").addEventListener("change", () => {
  state.draftFilter = $("#draft-status").value;
  loadEmail();
});
$("#generate-drafts-btn").addEventListener("click", generateDrafts);
$("#send-drafts-btn").addEventListener("click", sendApproved);
const genSocial = $("#generate-social-btn");
if (genSocial) genSocial.addEventListener("click", generateSocial);
const newPost = $("#new-post-btn");
if (newPost) newPost.addEventListener("click", () => openPostDialog(null));
const spf = $("#social-platform-filter");
if (spf) spf.addEventListener("change", (e) => { state.postPlatform = e.target.value; loadSocial(); });
const ssf = $("#social-status-filter");
if (ssf) ssf.addEventListener("change", (e) => { state.postFilter = e.target.value; loadSocial(); });
const postsEl = $("#posts");
if (postsEl) postsEl.addEventListener("click", (e) => { const btn = e.target.closest("button[data-action]"); if (btn) handlePostAction(btn); });
const postForm = $("#post-form");
if (postForm) postForm.addEventListener("submit", (e) => { e.preventDefault(); savePost(false).catch(err => showToast(err.message, true)); });
const postApprove = $("#post-approve-btn");
if (postApprove) postApprove.addEventListener("click", () => savePost(true).catch(err => showToast(err.message, true)));
$("#replies-btn").addEventListener("click", checkReplies);
$("#pause-btn").addEventListener("click", togglePause);
$("#auth-btn").addEventListener("click", checkAuth);
$("#draft-form").addEventListener("submit", (event) => saveDraft(event, false));
$("#draft-approve-btn").addEventListener("click", (event) => saveDraft(event, true));
$("#draft-dialog").addEventListener("click", (event) => {
  if (event.target === $("#draft-dialog")) $("#draft-dialog").close();
});

$("#import-btn").addEventListener("click", openImport);
$("#import-file").addEventListener("change", pickFile);
$("#preview-btn").addEventListener("click", previewImport);
$("#import-confirm").addEventListener("click", confirmImport);

$("#add-lead-btn").addEventListener("click", () => {
  $("#lead-form").reset();
  $("#lead-dialog").showModal();
});
$("#lead-form").addEventListener("submit", addLead);

$("#tasks").addEventListener("click", (event) => {
  const actionButton = event.target.closest("[data-action]");
  if (!actionButton) return;
  const action = actionButton.dataset.action;
  if (action === "toggle") toggleTask(actionButton);
  if (action === "delete") deleteTask(actionButton);
});

document.querySelectorAll("[data-close]").forEach((button) => {
  button.addEventListener("click", () => {
    const dialog = button.closest("dialog");
    if (dialog) dialog.close();
  });
});

$("#digest-dialog").addEventListener("click", (event) => {
  if (event.target === $("#digest-dialog")) $("#digest-dialog").close();
});

window.addEventListener("focus", () => {
  if (document.visibilityState === "visible") refreshAll();
});

setInterval(() => {
  const typing = document.activeElement === $("#task-title");
  const dialogOpen = [...document.querySelectorAll("dialog")].some((dialog) => dialog.open);
  if (document.visibilityState === "visible" && !typing && !dialogOpen) refreshAll();
}, 60000);

load();
