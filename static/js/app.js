const DEMO_PHONE = "browser-demo";
const HEALTH_POLL_MS = 30000;
const REVISION_POLL_MS = 5000;

let selectedPhone = null;
let knownRevision = -1;
let cachedHealth = null;
let cachedConversationsJson = "";
let cachedMessagesJson = "";
let healthTimer = null;
let revisionTimer = null;

const els = {
  statusPill: document.getElementById("status-pill"),
  statusText: document.getElementById("status-text"),
  conversationList: document.getElementById("conversation-list"),
  messages: document.getElementById("messages"),
  welcomeCard: document.getElementById("welcome-card"),
  chatTitle: document.getElementById("chat-title"),
  chatSubtitle: document.getElementById("chat-subtitle"),
  composer: document.getElementById("composer"),
  composerHint: document.getElementById("composer-hint"),
  replyForm: document.getElementById("reply-form"),
  replyInput: document.getElementById("reply-input"),
  btnReset: document.getElementById("btn-reset"),
  btnNewDemo: document.getElementById("btn-new-demo"),
  demoCard: document.getElementById("demo-card"),
  demoForm: document.getElementById("demo-form"),
  demoInput: document.getElementById("demo-input"),
  webhookUrl: document.getElementById("webhook-url"),
  verifyToken: document.getElementById("verify-token"),
  statSessions: document.getElementById("stat-sessions"),
  statConversations: document.getElementById("stat-conversations"),
  metaGrid: document.getElementById("meta-grid"),
  metaStatusText: document.getElementById("meta-status-text"),
  metaPhoneText: document.getElementById("meta-phone-text"),
  toast: document.getElementById("toast"),
};

function showToast(message) {
  els.toast.textContent = message;
  els.toast.classList.add("show");
  setTimeout(() => els.toast.classList.remove("show"), 2200);
}

function formatPhone(phone) {
  if (phone === DEMO_PHONE) return "AI Playground";
  return phone.startsWith("+") ? phone : `+${phone}`;
}

function formatTime(iso) {
  if (!iso) return "";
  const d = new Date(iso);
  return d.toLocaleString(undefined, {
    month: "short",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  });
}

function escapeHtml(text) {
  const div = document.createElement("div");
  div.textContent = text;
  return div.innerHTML;
}

async function fetchJson(url, options) {
  const res = await fetch(url, options);
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    throw new Error(err.detail || `Request failed (${res.status})`);
  }
  return res.json();
}

function applyHealth(data) {
  cachedHealth = data;
  els.statusPill.classList.add("online");
  els.statusText.textContent = "Online";
  els.webhookUrl.textContent = data.webhook_url;
  els.verifyToken.textContent = data.verify_token;
  els.statSessions.textContent = data.active_sessions;
  els.statConversations.textContent = data.conversations;

  if (!els.welcomeCard.hidden) {
    els.metaGrid.innerHTML = `
      <dt>Webhook</dt><dd>${escapeHtml(data.webhook_url)}</dd>
      <dt>Phone number ID</dt><dd>${escapeHtml(data.phone_number_id)}</dd>
    `;
  }
}

async function loadMetaStatus() {
  try {
    const data = await fetchJson("/api/meta-status");
    if (data.token_valid) {
      els.metaStatusText.textContent = "Token valid — ready to send replies";
      els.metaStatusText.className = "meta-status ok";
      els.metaPhoneText.textContent = `Business number: ${data.display_phone_number || "unknown"} (${data.verified_name || "unverified"})`;
    } else {
      els.metaStatusText.textContent = `Token invalid: ${data.error || "check Meta dashboard"}`;
      els.metaStatusText.className = "meta-status error";
      els.metaPhoneText.textContent = "Regenerate token in Meta → WhatsApp → API Setup";
    }
  } catch (err) {
    els.metaStatusText.textContent = "Could not check Meta connection";
    els.metaStatusText.className = "meta-status error";
    els.metaPhoneText.textContent = err.message;
  }
}

async function loadHealth(force = false) {
  if (!force && cachedHealth) {
    applyHealth(cachedHealth);
    return cachedHealth;
  }
  const data = await fetchJson("/api/health");
  applyHealth(data);
  if (typeof data.revision === "number") {
    knownRevision = Math.max(knownRevision, data.revision);
  }
  return data;
}

function renderConversations(items) {
  if (!items.length) {
    if (!els.conversationList.querySelector(".empty-state")) {
      els.conversationList.innerHTML = '<p class="empty-state">No conversations yet</p>';
    }
    return;
  }

  const html = items
    .map(
      (c) => `
      <button type="button" class="conversation-item ${c.phone === selectedPhone ? "active" : ""}" data-phone="${escapeHtml(c.phone)}">
        <div class="phone">${escapeHtml(formatPhone(c.phone))}</div>
        <div class="preview">${c.last_role === "user" ? "→ " : "← "}${escapeHtml(c.last_message || "…")}</div>
        <div class="meta">${c.message_count} messages · ${formatTime(c.last_at)}</div>
      </button>
    `
    )
    .join("");

  if (els.conversationList.innerHTML !== html) {
    els.conversationList.innerHTML = html;
    els.conversationList.querySelectorAll(".conversation-item").forEach((btn) => {
      btn.addEventListener("click", () => selectConversation(btn.dataset.phone));
    });
  } else {
    els.conversationList.querySelectorAll(".conversation-item").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.phone === selectedPhone);
    });
  }
}

async function loadConversations(force = false) {
  const data = await fetchJson("/api/conversations");
  const json = JSON.stringify(data.conversations);
  if (!force && json === cachedConversationsJson) {
    return data.conversations;
  }
  cachedConversationsJson = json;
  if (typeof data.revision === "number") {
    knownRevision = data.revision;
  }
  renderConversations(data.conversations);
  return data.conversations;
}

function renderMessages(messages) {
  els.welcomeCard.hidden = true;
  els.messages.querySelectorAll(".empty-state").forEach((n) => n.remove());

  if (!messages.length) {
    if (!els.messages.querySelector(".empty-state")) {
      const empty = document.createElement("p");
      empty.className = "empty-state";
      empty.textContent = "No messages in this thread yet.";
      els.messages.appendChild(empty);
    }
    els.messages.querySelectorAll(".bubble").forEach((b) => b.remove());
    return;
  }

  const atBottom =
    els.messages.scrollHeight - els.messages.scrollTop - els.messages.clientHeight < 80;

  const existing = els.messages.querySelectorAll(".bubble");
  if (existing.length === messages.length) {
    let same = true;
    existing.forEach((node, index) => {
      const msg = messages[index];
      if (node.dataset.role !== msg.role || node.dataset.text !== msg.text) {
        same = false;
      }
    });
    if (same) {
      return;
    }
  }

  els.messages.querySelectorAll(".bubble").forEach((b) => b.remove());
  messages.forEach((msg) => {
    const bubble = document.createElement("div");
    bubble.className = `bubble ${msg.role}`;
    bubble.dataset.role = msg.role;
    bubble.dataset.text = msg.text;
    bubble.innerHTML = `${escapeHtml(msg.text)}<time>${formatTime(msg.at)}</time>`;
    els.messages.appendChild(bubble);
  });

  if (atBottom) {
    els.messages.scrollTop = els.messages.scrollHeight;
  }
}

async function loadMessages(phone, force = false) {
  const data = await fetchJson(`/api/conversations/${encodeURIComponent(phone)}/messages`);
  const json = JSON.stringify(data.messages);
  if (!force && json === cachedMessagesJson && phone === selectedPhone) {
    return data.messages;
  }
  if (phone === selectedPhone) {
    cachedMessagesJson = json;
    if (typeof data.revision === "number") {
      knownRevision = data.revision;
    }
    renderMessages(data.messages);
  }
  return data.messages;
}

function selectConversation(phone) {
  selectedPhone = phone;
  cachedMessagesJson = "";
  const isDemo = phone === DEMO_PHONE;

  els.chatTitle.textContent = formatPhone(phone);
  els.chatSubtitle.textContent = isDemo
    ? "Browser-only test — replies are not sent to WhatsApp"
    : "Live WhatsApp thread";

  els.composer.hidden = isDemo;
  els.demoCard.hidden = !isDemo;
  els.btnReset.hidden = false;
  els.composerHint.textContent = isDemo
    ? ""
    : "Manual replies are sent directly to the customer via WhatsApp.";

  loadMessages(phone, true);
  loadConversations(true);
}

async function refreshData(force = false) {
  try {
    await loadHealth(force);
    await loadConversations(force);
    if (selectedPhone) {
      await loadMessages(selectedPhone, force);
    }
  } catch (err) {
    els.statusPill.classList.remove("online");
    els.statusText.textContent = "Offline";
    console.error(err);
  }
}

async function pollRevision() {
  if (document.hidden) {
    return;
  }
  try {
    const { revision } = await fetchJson("/api/revision");
    if (revision !== knownRevision) {
      knownRevision = revision;
      cachedConversationsJson = "";
      cachedMessagesJson = "";
      await refreshData(true);
    }
  } catch (err) {
    els.statusPill.classList.remove("online");
    els.statusText.textContent = "Offline";
    console.error(err);
  }
}

function startPolling() {
  if (healthTimer) clearInterval(healthTimer);
  if (revisionTimer) clearInterval(revisionTimer);
  healthTimer = setInterval(() => loadHealth(true), HEALTH_POLL_MS);
  revisionTimer = setInterval(pollRevision, REVISION_POLL_MS);
}

els.btnNewDemo.addEventListener("click", () => selectConversation(DEMO_PHONE));

els.btnReset.addEventListener("click", async () => {
  if (!selectedPhone || !confirm("Clear this conversation and AI memory?")) return;
  await fetchJson(`/api/conversations/${encodeURIComponent(selectedPhone)}`, { method: "DELETE" });
  knownRevision += 1;
  cachedConversationsJson = "";
  cachedMessagesJson = "";
  showToast("Conversation reset");
  if (selectedPhone === DEMO_PHONE) {
    await loadMessages(DEMO_PHONE, true);
  } else {
    selectedPhone = null;
    els.welcomeCard.hidden = false;
    els.composer.hidden = true;
    els.btnReset.hidden = true;
    els.demoCard.hidden = true;
    els.chatTitle.textContent = "Select a conversation";
    els.chatSubtitle.textContent = "Messages from WhatsApp appear here in real time";
    els.messages.querySelectorAll(".bubble, .empty-state").forEach((n) => n.remove());
  }
  await refreshData(true);
});

els.replyForm.addEventListener("submit", async (e) => {
  e.preventDefault();
  const text = els.replyInput.value.trim();
  if (!text || !selectedPhone || selectedPhone === DEMO_PHONE) return;

  els.replyInput.disabled = true;
  try {
    await fetchJson(`/api/conversations/${encodeURIComponent(selectedPhone)}/reply`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ text }),
    });
    els.replyInput.value = "";
    knownRevision += 1;
    cachedConversationsJson = "";
    cachedMessagesJson = "";
    showToast("Sent via WhatsApp");
    await loadMessages(selectedPhone, true);
    await loadConversations(true);
  } catch (err) {
    showToast(err.message);
  } finally {
    els.replyInput.disabled = false;
    els.replyInput.focus();
  }
});

els.demoForm.addEventListener("submit", async (e) => {
  e.preventDefault();
  const message = els.demoInput.value.trim();
  if (!message) return;

  const btn = els.demoForm.querySelector("button");
  btn.disabled = true;
  btn.textContent = "Thinking…";
  try {
    const result = await fetchJson("/api/simulate", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ message }),
    });
    els.demoInput.value = "";
    knownRevision += 1;
    cachedConversationsJson = "";
    cachedMessagesJson = "";
    selectConversation(DEMO_PHONE);
    showToast(result.reply ? "AI replied" : "No reply returned");
  } catch (err) {
    showToast(err.message);
  } finally {
    btn.disabled = false;
    btn.textContent = "Send to AI";
  }
});

document.querySelectorAll("[data-copy]").forEach((btn) => {
  btn.addEventListener("click", async () => {
    const id = btn.dataset.copy;
    const text = document.getElementById(id).textContent;
    await navigator.clipboard.writeText(text);
    showToast("Copied to clipboard");
  });
});

document.addEventListener("visibilitychange", () => {
  if (!document.hidden) {
    pollRevision();
  }
});

refreshData(true);
loadMetaStatus();
startPolling();
