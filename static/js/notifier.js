// notifier.js — real-time notifications: bell badge, dropdown, toasts, polling
import { api, toast } from "./api.js";

let pollingInterval = null;
let lastSince = null;
let isPaused = false;

export function startNotifier() {
  if (pollingInterval) return;

  pollNotifications(true);

  pollingInterval = setInterval(() => {
    if (!isPaused && !document.hidden) {
      pollNotifications(false);
    }
  }, 5000);

  document.addEventListener("visibilitychange", () => {
    isPaused = document.hidden;
    if (!isPaused) {
      pollNotifications(false);
    }
  });
}

export function stopNotifier() {
  if (pollingInterval) {
    clearInterval(pollingInterval);
    pollingInterval = null;
  }
}

async function pollNotifications(isInitial) {
  const user = window.ARGUS?.user;
  if (!user) return;
  if (user.role === "branch_officer" || user.role === "branch_manager") return;

  const url = new URL("/api/notifications", window.location.origin);
  if (lastSince && !isInitial) {
    url.searchParams.set("since", lastSince);
  }
  url.searchParams.set("limit", "30");

  try {
    const data = await api(url.pathname + url.search);
    if (!data || !Array.isArray(data.items)) {
      return;
    }
    updateBellUI(data.unread_count || 0);

    if (isInitial) {
      lastSince = new Date().toISOString();
      return;
    }

    if (data.items.length > 0) {
      lastSince = data.items[0].created_at;
      data.items.forEach((item, i) => {
        setTimeout(() => {
          toast(item.message, "warn", {
            duration: 6000,
            onClick: () => {
              if (item.case_id) {
                window.location.hash = `#war-room?case=${encodeURIComponent(item.case_id)}`;
              }
            },
          });
        }, i * 150);
      });
    }
  } catch (e) {
    console.warn("Notification poll failed:", e);
  }
}

function updateBellUI(unreadCount) {
  const badge = document.getElementById("notifCount");
  if (!badge) return;

  if (unreadCount > 0) {
    badge.textContent = unreadCount > 9 ? "9+" : unreadCount;
    badge.classList.remove("hidden");
  } else {
    badge.classList.add("hidden");
  }
}

export async function toggleNotificationPanel() {
  const panel = document.getElementById("notifPanel");
  if (!panel) return;

  if (!panel.classList.contains("hidden")) {
    panel.classList.add("hidden");
    return;
  }

  const list = panel.querySelector(".notif-list");
  if (list) {
    list.innerHTML = `<div class="p-4 text-center text-slate-500 text-sm">Loading…</div>`;
  }

  let data = null;
  try {
    data = await api("/api/notifications?limit=30");
  } catch (e) {
    if (list) list.innerHTML = `<div class="p-4 text-center text-danger text-sm">Could not load notifications.</div>`;
    return;
  }
  if (!data || !list) return;

  if (!data.items || data.items.length === 0) {
    list.innerHTML = `<div class="p-4 text-center text-slate-500 text-sm">No notifications.</div>`;
  } else {
    list.innerHTML = data.items.map(item => `
      <div class="p-3 border-b border-white/5 hover:bg-white/5 cursor-pointer ${item.read ? "opacity-60" : ""}"
           data-id="${item.id}" data-case="${item.case_id || ""}">
        <div class="flex justify-between items-start gap-2">
          <div class="text-xs text-slate-300">${escapeHtml(item.message)}</div>
          <div class="text-[10px] text-slate-500 shrink-0">${formatTime(item.created_at)}</div>
        </div>
        ${item.case_id ? `<div class="text-[10px] font-mono text-gold mt-1">${escapeHtml(item.case_id)}</div>` : ""}
      </div>
    `).join("");

    list.querySelectorAll("[data-id]").forEach(el => {
      el.addEventListener("click", async () => {
        const id = el.dataset.id;
        const caseId = el.dataset.case;
        try {
          await api("/api/notifications/read", { method: "POST", body: { ids: [id] } });
        } catch (e) {}
        el.classList.add("opacity-60");
        if (caseId) {
          panel.classList.add("hidden");
          window.location.hash = `#war-room?case=${encodeURIComponent(caseId)}`;
        }
      });
    });
  }

  panel.classList.remove("hidden");

  const markAllBtn = panel.querySelector(".mark-all-read");
  if (markAllBtn) {
    markAllBtn.onclick = async (e) => {
      e.stopPropagation();
      try {
        await api("/api/notifications/read", { method: "POST", body: { all: true } });
        list.innerHTML = `<div class="p-4 text-center text-slate-500 text-sm">No notifications.</div>`;
        updateBellUI(0);
      } catch (e) {}
    };
  }

  const closeHandler = (e) => {
    if (!panel.contains(e.target) && e.target.id !== "notifBtn") {
      panel.classList.add("hidden");
      document.removeEventListener("click", closeHandler);
    }
  };
  setTimeout(() => document.addEventListener("click", closeHandler), 10);
}

function formatTime(iso) {
  try {
    const d = new Date(iso);
    return d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
  } catch (e) {
    return "";
  }
}

function escapeHtml(s) {
  return String(s ?? "").replace(/[&<>"']/g, c =>
    ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", "\"": "&quot;", "'": "&#39;" }[c])
  );
}
