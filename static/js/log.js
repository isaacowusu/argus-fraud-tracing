// log.js — Read-only audit log viewer for supervisors and auditors.
import { api, toast } from "./api.js";

let root = null;
let state = { limit: 100, offset: 0, total: 0 };
let unmounted = false;

const CAN_EXPORT = () => window.ARGUS.user.role === "auditor";

export async function mountLog(el) {
  root = el;
  unmounted = false;

  el.innerHTML = `
    <div class="space-y-4">
      <div class="bg-panel border border-white/5 rounded-2xl p-4 sm:p-5">
        <div class="flex items-center gap-3 mb-4">
          <h2 class="text-sm uppercase tracking-wider text-gold font-semibold">
            Audit log
          </h2>
          ${CAN_EXPORT() ? `
            <button id="exportBtn"
                    class="ml-auto min-h-[36px] px-3 rounded-lg text-xs bg-white/5 hover:bg-white/10 border border-white/10 text-slate-200">
              Export CSV
            </button>
          ` : ""}
        </div>

        <div class="grid grid-cols-1 md:grid-cols-5 gap-3 mb-4">
          <div>
            <label class="block text-[10px] uppercase tracking-wider text-slate-500 mb-1">User</label>
            <input id="fUser" class="w-full bg-ink border border-white/10 rounded-lg px-3 py-2 text-sm font-mono text-slate-100 focus:outline-none focus:border-gold">
          </div>
          <div>
            <label class="block text-[10px] uppercase tracking-wider text-slate-500 mb-1">Action</label>
            <input id="fAction" class="w-full bg-ink border border-white/10 rounded-lg px-3 py-2 text-sm font-mono text-slate-100 focus:outline-none focus:border-gold">
          </div>
          <div>
            <label class="block text-[10px] uppercase tracking-wider text-slate-500 mb-1">Case</label>
            <input id="fCase" class="w-full bg-ink border border-white/10 rounded-lg px-3 py-2 text-sm font-mono text-slate-100 focus:outline-none focus:border-gold">
          </div>
          <div>
            <label class="block text-[10px] uppercase tracking-wider text-slate-500 mb-1">From</label>
            <input id="fFrom" type="date" class="w-full bg-ink border border-white/10 rounded-lg px-3 py-2 text-sm font-mono text-slate-100 focus:outline-none focus:border-gold">
          </div>
          <div>
            <label class="block text-[10px] uppercase tracking-wider text-slate-500 mb-1">To</label>
            <input id="fTo" type="date" class="w-full bg-ink border border-white/10 rounded-lg px-3 py-2 text-sm font-mono text-slate-100 focus:outline-none focus:border-gold">
          </div>
        </div>
        <div class="flex gap-2">
          <button id="applyBtn"
                  class="min-h-[36px] px-4 rounded-lg text-xs bg-gold text-ink font-semibold hover:brightness-110">
            Apply filters
          </button>
          <button id="clearBtn"
                  class="min-h-[36px] px-4 rounded-lg text-xs bg-white/5 hover:bg-white/10 border border-white/10 text-slate-200">
            Clear
          </button>
        </div>
      </div>

      <div class="bg-panel border border-white/5 rounded-2xl overflow-hidden">
        <div id="logTable" class="overflow-x-auto">
          <div class="p-8 text-center text-slate-500 text-sm">Loading…</div>
        </div>
        <div class="p-4 flex items-center justify-between border-t border-white/5">
          <button id="prevBtn"
                  class="min-h-[36px] px-3 rounded-lg text-xs bg-white/5 hover:bg-white/10 border border-white/10 text-slate-200 disabled:opacity-40 disabled:cursor-not-allowed">
            Previous
          </button>
          <div id="pageInfo" class="text-xs font-mono text-slate-500"></div>
          <button id="nextBtn"
                  class="min-h-[36px] px-3 rounded-lg text-xs bg-white/5 hover:bg-white/10 border border-white/10 text-slate-200 disabled:opacity-40 disabled:cursor-not-allowed">
            Next
          </button>
        </div>
      </div>
    </div>
  `;

  el.querySelector("#applyBtn").addEventListener("click", () => {
    state.offset = 0;
    load();
  });
  el.querySelector("#clearBtn").addEventListener("click", () => {
    for (const id of ["fUser", "fAction", "fCase", "fFrom", "fTo"]) {
      const n = el.querySelector("#" + id);
      if (n) n.value = "";
    }
    state.offset = 0;
    load();
  });
  el.querySelector("#prevBtn").addEventListener("click", () => {
    if (state.offset === 0) return;
    state.offset = Math.max(0, state.offset - state.limit);
    load();
  });
  el.querySelector("#nextBtn").addEventListener("click", () => {
    if (state.offset + state.limit >= state.total) return;
    state.offset += state.limit;
    load();
  });
  if (CAN_EXPORT()) {
    el.querySelector("#exportBtn").addEventListener("click", doExport);
  }

  await load();
}

export function unmountLog() {
  unmounted = true;
  root = null;
}

function filtersToParams() {
  if (!root) return "";
  const q = new URLSearchParams();
  const u = root.querySelector("#fUser").value.trim();
  const a = root.querySelector("#fAction").value.trim();
  const c = root.querySelector("#fCase").value.trim();
  const from = root.querySelector("#fFrom").value;
  const to = root.querySelector("#fTo").value;
  if (u) q.set("user", u);
  if (a) q.set("action", a);
  if (c) q.set("case_id", c);
  if (from) q.set("date_from", from + "T00:00:00");
  if (to) q.set("date_to", to + "T23:59:59");
  return q.toString();
}

async function load() {
  const el = root?.querySelector("#logTable");
  if (!el) return;
  el.innerHTML = `<div class="p-8 text-center text-slate-500 text-sm">Loading…</div>`;
  const params = new URLSearchParams(filtersToParams());
  params.set("limit", String(state.limit));
  params.set("offset", String(state.offset));
  let r = null;
  try { r = await api("/api/audit-log?" + params.toString()); }
  catch (e) { el.innerHTML = `<div class="p-8 text-center text-danger text-sm">Could not load audit log.</div>`; return; }
  if (unmounted || !r) return;
  state.total = r.total || 0;
  renderTable(r.items || []);
  renderPager();
}

function renderTable(items) {
  const el = root?.querySelector("#logTable");
  if (!el) return;
  if (!items.length) {
    el.innerHTML = `<div class="p-8 text-center text-slate-500 text-sm">No entries match the filters.</div>`;
    return;
  }
  el.innerHTML = `
    <table class="w-full text-left text-xs font-mono">
      <thead class="bg-navyDeep/50 text-[10px] uppercase tracking-wider text-slate-500">
        <tr>
          <th class="px-3 py-2">Time</th>
          <th class="px-3 py-2">User</th>
          <th class="px-3 py-2">Role</th>
          <th class="px-3 py-2">Action</th>
          <th class="px-3 py-2">Case</th>
          <th class="px-3 py-2">Account</th>
          <th class="px-3 py-2">Detail</th>
        </tr>
      </thead>
      <tbody>
        ${items.map(r => `
          <tr class="border-t border-white/5 hover:bg-white/5">
            <td class="px-3 py-2 text-slate-400 whitespace-nowrap">${escapeHtml((r.ts || "").replace("T", " ").slice(0, 19))}</td>
            <td class="px-3 py-2 text-slate-200">${escapeHtml(r.username || "—")}</td>
            <td class="px-3 py-2 text-slate-400">${escapeHtml(r.role || "—")}</td>
            <td class="px-3 py-2 text-gold">${escapeHtml(r.action || "")}</td>
            <td class="px-3 py-2 text-slate-300">${escapeHtml(r.case_id || "—")}</td>
            <td class="px-3 py-2 text-slate-400">${escapeHtml(r.account_id || "—")}</td>
            <td class="px-3 py-2 text-slate-500 max-w-[320px] truncate" title="${escapeHtml(r.detail || "")}">${escapeHtml(r.detail || "—")}</td>
          </tr>
        `).join("")}
      </tbody>
    </table>`;
}

function renderPager() {
  const info = root?.querySelector("#pageInfo");
  const prev = root?.querySelector("#prevBtn");
  const next = root?.querySelector("#nextBtn");
  if (!info || !prev || !next) return;
  const start = state.offset + 1;
  const end = Math.min(state.offset + state.limit, state.total);
  info.textContent = state.total === 0
    ? "0 results"
    : `${start}–${end} of ${state.total}`;
  prev.disabled = state.offset === 0;
  next.disabled = state.offset + state.limit >= state.total;
}

function doExport() {
  const params = new URLSearchParams(filtersToParams());
  const url = "/api/audit-log/export.csv" + (params.toString() ? "?" + params : "");
  const a = document.createElement("a");
  a.href = url;
  a.rel = "noopener";
  document.body.appendChild(a);
  a.click();
  a.remove();
  toast("Audit log exported.", "ok");
}

function escapeHtml(s) {
  return String(s ?? "").replace(/[&<>"']/g, c =>
    ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", "\"": "&quot;", "'": "&#39;" }[c]));
}
