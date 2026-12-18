// home.js — Home tab: KPI cards, approvals banner, cases table.
import { api, toast } from "./api.js";

let root = null;
let filter = { status: "all", q: "", source: "all", limit: 20, offset: 0 };
let cardsState = { open: 0, closed: 0, frozen: 0 };
let unmounted = false;

function countUp(el, target, ms = 700) {
  const start = performance.now();
  const from = 0;
  function step(now) {
    const t = Math.min(1, (now - start) / ms);
    const v = Math.round(from + (target - from) * (1 - Math.pow(1 - t, 3)));
    el.textContent = v.toLocaleString();
    if (t < 1) requestAnimationFrame(step);
  }
  requestAnimationFrame(step);
}

function card(id, label, sub) {
  return `
    <button data-card="${id}" class="text-left bg-panel border border-white/5 rounded-2xl p-5
            hover:border-gold/60 transition focus:outline-none focus:ring-2 focus:ring-gold/50">
      <div class="text-xs uppercase tracking-wider text-slate-400">${label}</div>
      <div class="text-3xl font-bold text-gold font-mono mt-2" id="kpi-${id}">0</div>
      <div class="text-[11px] text-slate-500 mt-1">${sub}</div>
    </button>`;
}

export async function mountHome(el) {
  root = el;
  unmounted = false;
  el.innerHTML = `
    <div class="grid grid-cols-1 md:grid-cols-3 gap-4 mb-6">
      ${card("open",   "Open Cases",     "Includes cases needing triage")}
      ${card("closed", "Closed Cases",   "Resolved in any outcome")}
      ${card("frozen", "Frozen Accounts","Active holds across all cases")}
    </div>

    <div id="approvalsBanner" class="hidden mb-6"></div>

    <div class="bg-panel border border-white/5 rounded-2xl overflow-hidden">
      <div class="p-4 sm:p-5 flex flex-col lg:flex-row lg:items-center gap-3 border-b border-white/5">
        <h2 class="text-sm uppercase tracking-wider text-gold font-semibold">Cases</h2>
        <div class="flex-1"></div>
        <input id="caseSearch" type="search" placeholder="Search case ID, victim, or account"
               class="w-full lg:w-72 bg-ink border border-white/10 rounded-lg px-3 py-2 min-h-[40px]
                      text-sm font-mono text-slate-100 placeholder:text-slate-500
                      focus:outline-none focus:border-gold">
        <div class="flex gap-2">
          <select id="caseSource"
                  class="bg-ink border border-white/10 rounded-lg px-3 py-2 min-h-[40px] text-sm text-slate-200
                         focus:outline-none focus:border-gold">
            <option value="all">All sources</option>
            <option value="staff">Staff</option>
            <option value="ussd">USSD</option>
            <option value="branch">Branch</option>
          </select>
          <select id="caseStatus"
                  class="bg-ink border border-white/10 rounded-lg px-3 py-2 min-h-[40px] text-sm text-slate-200
                         focus:outline-none focus:border-gold">
            <option value="all">All</option>
            <option value="open">Open</option>
            <option value="closed">Closed</option>
          </select>
        </div>
      </div>

      <div id="casesTable" class="overflow-x-auto">
        <div class="p-8 text-center text-slate-500 text-sm">Loading cases…</div>
      </div>

      <div class="p-4 flex justify-center border-t border-white/5">
        <button id="loadMore" class="hidden min-h-[40px] px-4 rounded-lg text-sm bg-white/5 hover:bg-white/10
                border border-white/10 text-slate-200">
          Load more
        </button>
      </div>
    </div>
  `;

  el.querySelectorAll("[data-card]").forEach(btn => {
    btn.addEventListener("click", () => {
      const k = btn.dataset.card;
      if (k === "frozen") { showFrozenModal(); return; }
      filter.status = k === "open" ? "open" : (k === "closed" ? "closed" : "all");
      filter.offset = 0;
      document.getElementById("caseStatus").value = filter.status;
      loadCases(true);
    });
  });

  let searchTimer = null;
  el.querySelector("#caseSearch").addEventListener("input", (e) => {
    clearTimeout(searchTimer);
    searchTimer = setTimeout(() => {
      filter.q = e.target.value.trim();
      filter.offset = 0;
      loadCases(true);
    }, 250);
  });
  el.querySelector("#caseStatus").addEventListener("change", (e) => {
    filter.status = e.target.value;
    filter.offset = 0;
    loadCases(true);
  });
  el.querySelector("#caseSource").addEventListener("change", (e) => {
    filter.source = e.target.value;
    filter.offset = 0;
    loadCases(true);
  });
  el.querySelector("#loadMore").addEventListener("click", () => {
    filter.offset += filter.limit;
    loadCases(false);
  });

  await Promise.all([loadSummary(), loadCases(true)]);
}

export function unmountHome() {
  unmounted = true;
  root = null;
}

async function loadSummary() {
  const s = await api("/api/dashboard/summary");
  if (unmounted || !s) return;
  cardsState.open = s.open_cases;
  cardsState.closed = s.closed_cases;
  cardsState.frozen = s.frozen_accounts;

  countUp(document.getElementById("kpi-open"),   s.open_cases);
  countUp(document.getElementById("kpi-closed"), s.closed_cases);
  countUp(document.getElementById("kpi-frozen"), s.frozen_accounts);

  const banner = document.getElementById("approvalsBanner");
  if (window.ARGUS.user.role === "supervisor" && s.pending_approvals > 0) {
    banner.classList.remove("hidden");
    banner.innerHTML = `
      <div class="rounded-2xl border border-amber/40 bg-amber/10 p-4 flex flex-col sm:flex-row sm:items-center gap-3">
        <div class="text-sm">
          <span class="font-semibold text-amber">Awaiting your approval (${s.pending_approvals})</span>
          <span class="text-slate-400 ml-2">Freeze requests or escalations need a decision.</span>
        </div>
        <div class="sm:ml-auto">
          <button id="goApprovals"
            class="min-h-[40px] px-4 rounded-lg bg-amber text-ink text-sm font-semibold hover:brightness-110">
            Review now
          </button>
        </div>
      </div>`;
    banner.querySelector("#goApprovals").addEventListener("click", () => {
      location.hash = "#war-room?focus=approvals";
    });
  } else {
    banner.classList.add("hidden");
  }
}

async function loadCases(reset) {
  const el = document.getElementById("casesTable");
  if (reset) el.innerHTML = `<div class="p-8 text-center text-slate-500 text-sm">Loading cases…</div>`;

  const params = new URLSearchParams({
    status: filter.status, q: filter.q, source: filter.source,
    limit: filter.limit, offset: filter.offset,
  });
  const data = await api(`/api/cases?${params}`);
  if (unmounted || !data) return;

  if (reset) el.innerHTML = "";

  if (!data.items.length && filter.offset === 0) {
    el.innerHTML = `<div class="p-10 text-center text-slate-500 text-sm">
      No cases match your filter. Report fraud from the War Room tab to open one.
    </div>`;
    document.getElementById("loadMore").classList.add("hidden");
    return;
  }

  if (filter.offset === 0) {
    const hdr = document.createElement("div");
    hdr.className = "hidden md:grid grid-cols-12 gap-3 px-5 py-3 text-[11px] uppercase tracking-wider text-slate-500 border-b border-white/5";
    hdr.innerHTML = `
      <div class="col-span-2">Case</div>
      <div class="col-span-3">Victim</div>
      <div class="col-span-2">Source</div>
      <div class="col-span-2 text-right">Reported / Disputed</div>
      <div class="col-span-2 text-right">Held / Secured</div>
      <div class="col-span-1 text-right">Status</div>`;
    el.appendChild(hdr);
  }

  data.items.forEach(c => {
    const row = document.createElement("button");
    row.className = "w-full text-left grid grid-cols-12 gap-3 px-5 py-3 border-b border-white/5 hover:bg-white/5 transition";
    const status = statusDisplay(c);
    row.innerHTML = `
      <div class="col-span-6 md:col-span-2 font-mono text-xs text-white truncate">${c.case_id}</div>
      <div class="col-span-6 md:col-span-3 text-sm truncate">
        <div class="text-slate-100">${escapeHtml(c.victim_name)}</div>
        <div class="text-[11px] font-mono text-slate-500">${c.victim_display}</div>
      </div>
      <div class="hidden md:block md:col-span-2">${sourceChip(c.source)}</div>
      <div class="hidden md:block md:col-span-2 text-right font-mono text-xs">
        ${c.reported_amount != null
          ? `<div class="text-slate-100">GHS ${fmt(c.reported_amount)}</div>
             <div class="text-[10px] text-slate-500">reported</div>`
          : `<div class="text-slate-300">GHS ${fmt(c.disputed_amount)}</div>`}
      </div>
      <div class="hidden md:block md:col-span-2 text-right font-mono text-xs">
        <span class="text-slate-300">GHS ${fmt(c.held_in_gcb)}</span>
        <span class="text-slate-500"> / </span>
        <span class="text-ok">GHS ${fmt(c.secured_amount)}</span>
      </div>
      <div class="col-span-12 md:col-span-1 md:text-right text-xs ${status.cls}">${status.text}</div>
    `;
    row.addEventListener("click", () => window.ARGUS.openCase(c.case_id));
    el.appendChild(row);
  });

  const shown = filter.offset + data.items.length;
  const more = shown < data.total;
  document.getElementById("loadMore").classList.toggle("hidden", !more);
  if (more) document.getElementById("loadMore").textContent =
    `Load more (${shown} of ${data.total})`;
}

function statusDisplay(c) {
  if (c.status === "Needs triage") return { text: "Needs triage", cls: "text-amber" };
  if (c.status === "Open")         return { text: "Open",         cls: "text-amber" };
  return { text: c.outcome ? `Closed · ${c.outcome}` : "Closed", cls: "text-ok" };
}

function sourceChip(source) {
  const map = {
    staff:  { label: "Staff",       cls: "bg-white/10 text-slate-300" },
    ussd:   { label: "USSD *442#",  cls: "bg-ice/20 text-ice border border-ice/40" },
    branch: { label: "Branch",      cls: "bg-amber/20 text-amber border border-amber/40" },
  };
  const s = map[source] || map.staff;
  return `<span class="inline-flex items-center text-[10px] uppercase font-bold px-2 py-0.5 rounded-full ${s.cls}">
            ${s.label}
          </span>`;
}

async function showFrozenModal() {
  const holds = await api("/api/holds");
  if (!holds) return;

  const backdrop = document.createElement("div");
  backdrop.className = "fixed inset-0 z-50 bg-black/70 backdrop-blur-sm flex items-center justify-center p-4";
  backdrop.innerHTML = `
    <div class="bg-panel border border-white/10 rounded-2xl max-w-2xl w-full max-h-[80vh] overflow-hidden flex flex-col">
      <div class="p-4 border-b border-white/5 flex items-center justify-between">
        <h3 class="text-sm uppercase tracking-wider text-ice font-semibold">
          Frozen accounts (${holds.length})
        </h3>
        <button class="close min-h-[36px] px-3 rounded-lg bg-white/5 hover:bg-white/10 text-sm">Close</button>
      </div>
      <div class="overflow-y-auto p-4 space-y-2">
        ${holds.length ? holds.map(h => `
          <div class="border border-white/10 rounded-lg p-3 hover:bg-white/5 cursor-pointer"
               data-case="${h.case_id}">
            <div class="flex items-center justify-between">
              <div class="font-mono text-xs text-slate-200">${fmtAcct(h.account_id)}</div>
              <div class="text-ice font-mono text-sm">GHS ${fmt(h.hold_amount)}</div>
            </div>
            <div class="text-[11px] text-slate-500 mt-1 font-mono">
              ${h.case_id} · approved by ${escapeHtml(h.approved_by || "—")} · ${(h.approved_at || "").replace("T", " ")}
            </div>
          </div>
        `).join("") : `<div class="text-center text-slate-500 py-10 text-sm">No active holds.</div>`}
      </div>
    </div>
  `;
  backdrop.addEventListener("click", (e) => { if (e.target === backdrop) backdrop.remove(); });
  backdrop.querySelector(".close").addEventListener("click", () => backdrop.remove());
  backdrop.querySelectorAll("[data-case]").forEach(el => {
    el.addEventListener("click", () => {
      backdrop.remove();
      window.ARGUS.openCase(el.dataset.case);
    });
  });
  document.body.appendChild(backdrop);
}

// --- helpers ---
function fmt(n) { return Number(n || 0).toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 }); }
function fmtAcct(id) { return String(id || ""); }
function escapeHtml(s) { return String(s ?? "").replace(/[&<>"']/g, c => ({ "&":"&amp;","<":"&lt;",">":"&gt;","\"":"&quot;","'":"&#39;" }[c])); }
