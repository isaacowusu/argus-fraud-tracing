// warroom.js — War Room: input stack, trace/retrace, freeze workflow,
// priority rail, pending approvals, blacklist action, mule registry panel.
import { api, toast } from "./api.js";

let root = null;
let currentCase = null;
let selectedAccount = null;
let unmounted = false;
let pendingOpenCaseId = null;
let canvasEntranceDone = false;

const ROLE = () => window.ARGUS.user.role;

// ---------------------------------------------------------------------------
// mount
// ---------------------------------------------------------------------------
export async function mountWarRoom(el) {
  root = el;
  unmounted = false;
  canvasEntranceDone = false;

  el.innerHTML = `
    <div class="grid grid-cols-1 lg:grid-cols-[1fr_360px] gap-5">
      <div class="space-y-5 min-w-0">

        <!-- ==================== INPUT STACK ==================== -->
        <div class="bg-panel border border-white/5 rounded-2xl p-4 sm:p-5">
          <div class="space-y-4">
            <div>
              <label for="victimInput" class="block text-xs uppercase tracking-wider text-slate-400 mb-1">
                Victim Account Number
              </label>
              <input id="victimInput" inputmode="numeric" autocomplete="off" spellcheck="false"
                     placeholder="2061010028105"
                     class="w-full bg-ink border border-white/10 rounded-lg px-3 py-2.5 min-h-[44px]
                            text-sm font-mono tracking-wide text-slate-100 placeholder:text-slate-500
                            focus:outline-none focus:border-gold tabular-nums"
                     style="letter-spacing: 0.5px"
                     ${ROLE() === "auditor" ? "disabled" : ""}>
              <p id="victimErr" class="text-danger text-xs mt-1 hidden"></p>
            </div>

            <div>
              <label for="amountInput" class="block text-xs uppercase tracking-wider text-slate-400 mb-1">
                Reported Amount (GHS)
              </label>
              <div class="flex items-stretch gap-2">
                <input id="amountInput" inputmode="decimal" autocomplete="off" spellcheck="false"
                       placeholder="4800"
                       class="flex-1 bg-ink border border-white/10 rounded-lg px-3 py-2.5 min-h-[44px]
                              text-sm font-mono tracking-wide text-slate-100 placeholder:text-slate-500
                              focus:outline-none focus:border-gold tabular-nums"
                       ${ROLE() === "auditor" ? "disabled" : ""}>
                <label class="flex items-center gap-2 px-3 rounded-lg border border-white/10
                              text-xs text-slate-300 whitespace-nowrap cursor-pointer hover:bg-white/5">
                  <input type="checkbox" id="amountUnknown" class="accent-[#C9962B]"
                         ${ROLE() === "auditor" ? "disabled" : ""}>
                  Amount unknown
                </label>
              </div>
              <p id="amountPreview" class="text-[11px] text-slate-500 mt-1 font-mono"></p>
            </div>

            <button id="traceBtn"
                    class="w-full min-h-[48px] px-5 rounded-lg bg-gold text-ink font-semibold
                           hover:brightness-110 transition disabled:opacity-60 disabled:cursor-not-allowed"
                    ${ROLE() === "auditor" ? "disabled title='Read-only role'" : ""}>
              Trace Money
            </button>
          </div>

          ${window.ARGUS.demoMode ? `
            <div class="mt-4 text-[11px]">
              <div class="text-slate-500 mb-1">Demo Scenarios:</div>
              <div class="grid grid-cols-2 gap-2">
                <button data-fill="2061010000001|4800" class="chip font-mono text-gold hover:underline text-left truncate">
                  Ama · 4800 · exact
                </button>
                <button data-fill="2061010000010|2500" class="chip font-mono text-gold hover:underline text-left truncate">
                  Nana · 2500 · exact
                </button>
                <button data-fill="2061010000001|4700" class="chip font-mono text-gold hover:underline text-left truncate">
                  Ama · 4700 · triage
                </button>
                <button data-fill="2061010028105|4800" class="chip font-mono text-amber font-bold hover:underline text-left truncate">
                  Structured sweep · 12 × 400
                </button>
              </div>
            </div>
          ` : ""}
        </div>

        <!-- ==================== CANVAS ==================== -->
        <div id="canvasWrap"
             class="cosmic-stage bg-panel border border-white/5 rounded-2xl relative overflow-hidden
                    flex flex-col"
             style="min-height: 60vh; min-height: 520px;">
          <div id="canvasEmpty"
               class="relative flex-1 flex items-center justify-center p-8 text-center"
               style="min-height: 480px;">
            ${emptyStateHtml()}
          </div>
          <div id="canvasBody"
               class="relative hidden flex-1 flex flex-col"
               style="min-height: 480px;"></div>
        </div>
      </div>

      <!-- ==================== RIGHT RAIL ==================== -->
      <aside class="lg:sticky lg:top-24 h-fit space-y-4">

        <!-- Mule registry -->
        <div class="bg-panel border border-amber/40 rounded-2xl p-4">
          <div class="flex items-center gap-2 mb-3">
            <h3 class="text-xs uppercase tracking-wider text-amber font-semibold">
              Mule registry
            </h3>
            <span id="blacklistCount"
                  class="ml-auto text-[10px] font-mono px-2 py-0.5 rounded-full
                         bg-amber/20 text-amber hidden">0</span>
          </div>
          <div id="blacklistList" class="space-y-2 text-sm text-slate-500">
            Loading…
          </div>
        </div>

        ${ROLE() === "supervisor" ? `
          <div id="approvalsCard" class="bg-panel border border-amber/40 rounded-2xl p-4">
            <div class="flex items-center gap-2 mb-3">
              <h3 class="text-xs uppercase tracking-wider text-amber font-semibold">Pending approvals</h3>
              <span id="approvalsCount"
                    class="ml-auto text-[10px] font-mono px-2 py-0.5 rounded-full
                           bg-amber/20 text-amber hidden">0</span>
            </div>
            <div id="approvalsList" class="space-y-2 text-sm text-slate-500">Loading…</div>
          </div>
        ` : ""}

        <div class="bg-panel border border-white/5 rounded-2xl p-4">
          <h3 class="text-xs uppercase tracking-wider text-gold font-semibold mb-3">Freeze priority</h3>
          <div id="priorityList" class="space-y-2 text-sm text-slate-500">No case loaded.</div>
        </div>
        <div class="bg-panel border border-white/5 rounded-2xl p-4">
          <h3 class="text-xs uppercase tracking-wider text-gold font-semibold mb-3">Selected account</h3>
          <div id="selectedAccount" class="text-sm text-slate-500">Click a node to inspect.</div>
        </div>
        <div class="bg-panel border border-white/5 rounded-2xl p-4">
          <h3 class="text-xs uppercase tracking-wider text-gold font-semibold mb-3">Case log</h3>
          <div id="caseLog" class="text-xs font-mono text-slate-400 space-y-1 max-h-72 overflow-y-auto">
            No case loaded.
          </div>
        </div>
      </aside>
    </div>

    <div id="mobileList" class="hidden mt-4 space-y-3"></div>
  `;

  // ----- wire input stack -----
  const victimInputEl = el.querySelector("#victimInput");
  const amountInputEl = el.querySelector("#amountInput");
  const amountUnknownEl = el.querySelector("#amountUnknown");
  const traceBtnEl = el.querySelector("#traceBtn");
  const victimErrEl = el.querySelector("#victimErr");
  const amountPreviewEl = el.querySelector("#amountPreview");

  victimInputEl.addEventListener("input", () => {
    victimInputEl.value = victimInputEl.value.replace(/\D/g, "").slice(0, 13);
    victimErrEl.classList.add("hidden");
    updateSubmit();
  });

  amountInputEl.addEventListener("input", () => {
    let v = amountInputEl.value.replace(/[^\d.]/g, "");
    const parts = v.split(".");
    if (parts.length > 2) v = parts[0] + "." + parts.slice(1).join("");
    if (parts[1] != null && parts[1].length > 2) v = parts[0] + "." + parts[1].slice(0, 2);
    amountInputEl.value = v;
    updatePreview();
    updateSubmit();
  });

  amountUnknownEl.addEventListener("change", () => {
    amountInputEl.disabled = amountUnknownEl.checked;
    if (amountUnknownEl.checked) amountInputEl.value = "";
    updatePreview();
    updateSubmit();
  });

  function updatePreview() {
    if (amountUnknownEl.checked) {
      amountPreviewEl.textContent = "Using the largest outgoing transfer as the estimate.";
      return;
    }
    const v = amountInputEl.value;
    if (!v) { amountPreviewEl.textContent = ""; return; }
    const n = Number(v);
    if (!isFinite(n)) { amountPreviewEl.textContent = ""; return; }
    amountPreviewEl.textContent = "GHS " + n.toLocaleString(undefined,
      { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  }

  function updateSubmit() {
    if (ROLE() === "auditor") { traceBtnEl.disabled = true; return; }
    const acctOk = (victimInputEl.value || "").length === 13;
    const amt = amountInputEl.value || "";
    const amtOk = amountUnknownEl.checked
      || (/^\d{1,7}(\.\d{1,2})?$/.test(amt)
          && Number(amt) > 0 && Number(amt) <= 1000000);
    traceBtnEl.disabled = !(acctOk && amtOk);
  }

  traceBtnEl.addEventListener("click", () => doTrace());
  el.querySelectorAll("[data-fill]").forEach(b => {
    b.addEventListener("click", () => {
      const [acct, amt] = b.dataset.fill.split("|");
      victimInputEl.value = acct;
      amountUnknownEl.checked = false;
      amountInputEl.disabled = false;
      amountInputEl.value = amt;
      updatePreview();
      updateSubmit();
      doTrace();
    });
  });
  updateSubmit();

  window.addEventListener("argus:open-case", onOpenCaseEvent);
  if (pendingOpenCaseId) {
    const id = pendingOpenCaseId; pendingOpenCaseId = null;
    try { await loadCase(id); } catch (err) { console.error("loadCase failed:", err); }
  }
  if (ROLE() === "supervisor") {
    try { await loadApprovals(); } catch (err) { console.error("loadApprovals failed:", err); }
  }
  await loadBlacklist();
}

export function unmountWarRoom() {
  unmounted = true;
  window.removeEventListener("argus:open-case", onOpenCaseEvent);
  root = null;
  currentCase = null;
  selectedAccount = null;
}

function onOpenCaseEvent(ev) {
  if (root) loadCase(ev.detail.caseId);
  else pendingOpenCaseId = ev.detail.caseId;
}

export function focusCase(id) { loadCase(id); }

// ---------------------------------------------------------------------------
// mule registry panel
// ---------------------------------------------------------------------------
async function loadBlacklist() {
  const list = root?.querySelector("#blacklistList");
  const badge = root?.querySelector("#blacklistCount");
  if (!list) return;
  let r = null;
  try {
    r = await api("/api/blacklist");
  } catch (e) {
    if (list) list.innerHTML = `<div class="text-danger text-sm">Failed to load registry.</div>`;
    return;
  }
  if (unmounted || !r) return;
  const items = (r.items || []).filter(x => x.status === "active");
  if (badge) {
    badge.textContent = String(items.length);
    badge.classList.toggle("hidden", items.length === 0);
  }
  if (!items.length) {
    list.innerHTML = `<div class="text-slate-500 text-sm">No entries.</div>`;
    return;
  }
  list.innerHTML = items.map(x => `
    <div class="border border-white/10 rounded-lg p-2 hover:bg-white/5">
      <div class="font-mono text-[11px] text-amber truncate"
           title="${escapeHtml(x.ghana_card)}">${escapeHtml(x.ghana_card)}</div>
      <div class="flex items-center justify-between mt-1 gap-2">
        <span class="text-[10px] text-slate-500">
          ${(x.last_flagged_at || "").replace("T", " ").slice(0, 16)}
        </span>
        <button data-copy="${escapeHtml(x.ghana_card)}"
                class="text-[10px] text-gold hover:underline shrink-0">Copy</button>
      </div>
    </div>`).join("");

  list.querySelectorAll("[data-copy]").forEach(b => {
    b.addEventListener("click", (e) => {
      e.stopPropagation();
      const val = b.dataset.copy;
      if (navigator.clipboard && navigator.clipboard.writeText) {
        navigator.clipboard.writeText(val).then(
          () => toast("Copied " + val, "ok"),
          () => toast("Copy failed", "error")
        );
      } else {
        toast(val, "ok", { duration: 8000 });
      }
    });
  });
}

// ---------------------------------------------------------------------------
// trace / load
// ---------------------------------------------------------------------------
async function doTrace() {
  if (!root) return;
  const victimInputEl = root.querySelector("#victimInput");
  const amountInputEl = root.querySelector("#amountInput");
  const amountUnknownEl = root.querySelector("#amountUnknown");
  const traceBtnEl = root.querySelector("#traceBtn");
  const victimErrEl = root.querySelector("#victimErr");

  victimErrEl.classList.add("hidden");

  const acct = (victimInputEl.value || "").trim();
  if (acct.length !== 13) {
    victimErrEl.textContent = "Account number must be 13 digits.";
    victimErrEl.classList.remove("hidden");
    return;
  }

  const body = { victim_account: acct };
  if (amountUnknownEl.checked) {
    body.amount_unknown = true;
  } else {
    const amt = (amountInputEl.value || "").trim();
    if (!/^\d{1,7}(\.\d{1,2})?$/.test(amt)) {
      victimErrEl.textContent = "Reported amount must be a valid number.";
      victimErrEl.classList.remove("hidden");
      return;
    }
    body.reported_amount = amt;
  }

  traceBtnEl.disabled = true;
  canvasEntranceDone = false;
  showTicker(["Finding outgoing transfers…", "Detecting fan-out and structuring…",
              "Scoring matches…", "Following hops (all branches)…",
              "Ranking freeze priority…"]);
  try {
    const c = await api("/api/trace", { method: "POST", body });
    if (!c) return;
    currentCase = c;
    renderCase();
  } catch (e) {
    hideTicker();
    if (e.status === 422) {
      victimErrEl.textContent = e.message || "No traceable transfers found.";
      victimErrEl.classList.remove("hidden");
      const cBody = root.querySelector("#canvasBody");
      const cEmpty = root.querySelector("#canvasEmpty");
      if (cEmpty) cEmpty.classList.add("hidden");
      if (cBody) {
        cBody.classList.remove("hidden");
        cBody.innerHTML = `
          <div class="p-6 text-danger text-sm border border-danger/40 bg-danger/10 rounded-xl m-4">
            ${escapeHtml(e.message || "No traceable transfers found.")}
          </div>`;
      }
    } else if (e.status === 409 && e.data && e.data.case_id) {
      victimErrEl.innerHTML = `A case already exists: <button type="button" class="underline text-gold" data-open-existing="${e.data.case_id}">${e.data.case_id}</button>`;
      victimErrEl.classList.remove("hidden");
      victimErrEl.querySelector("[data-open-existing]")?.addEventListener("click", () => {
        victimErrEl.classList.add("hidden");
        loadCase(e.data.case_id);
      });
    }
  } finally {
    traceBtnEl.disabled = false;
  }
}

async function loadCase(caseId) {
  canvasEntranceDone = false;
  let c = null;
  try {
    c = await api(`/api/cases/${caseId}`);
  } catch (e) {
    return;
  }
  if (!c) return;
  currentCase = c;
  if (root) {
    const victimInputEl = root.querySelector("#victimInput");
    const amountInputEl = root.querySelector("#amountInput");
    const amountUnknownEl = root.querySelector("#amountUnknown");
    if (victimInputEl) victimInputEl.value = c.victim.account_id;
    if (amountInputEl && c.reported_amount != null) {
      amountInputEl.value = String(c.reported_amount);
      if (amountUnknownEl) amountUnknownEl.checked = false;
      amountInputEl.disabled = false;
    } else if (amountUnknownEl) {
      amountUnknownEl.checked = true;
      amountInputEl.value = "";
      amountInputEl.disabled = true;
    }
  }
  renderCase();
}

// ---------------------------------------------------------------------------
// render
// ---------------------------------------------------------------------------
function renderCase() {
  if (!root || !currentCase) return;
  try {
    const cEmpty = root.querySelector("#canvasEmpty");
    const cBody = root.querySelector("#canvasBody");
    if (cEmpty) cEmpty.classList.add("hidden");
    if (cBody) cBody.classList.remove("hidden");

    renderHeader();
    renderCanvas();
    renderPriority();
    renderLog();
    renderSelected();
    hideTicker();
  } catch (err) {
    console.error("War Room render failed:", err);
    const target = root.querySelector("#canvasStage") || root.querySelector("#canvasBody");
    if (target) {
      target.innerHTML = `<div class="p-6 text-danger text-sm">
        Render error: ${escapeHtml(err.message)}. Refresh the page and report this.
      </div>`;
    }
  }
}

function renderHeader() {
  const c = currentCase;
  const s = c.summary || {};
  const statusText = c.status === "Open"
    ? `${c.case_id} — OPEN`
    : (c.status === "Needs triage"
       ? `${c.case_id} — NEEDS TRIAGE`
       : `${c.case_id} — CLOSED · ${c.outcome || "—"}`);
  const statusCls = (c.status === "Open" || c.status === "Needs triage")
    ? "text-amber" : "text-ok";
  const sourceChip = c.source === "ussd"
    ? `<span class="text-[10px] uppercase font-bold px-2 py-0.5 rounded-full bg-ice/20 text-ice border border-ice/40">USSD *442#</span>`
    : (c.source === "branch"
       ? `<span class="text-[10px] uppercase font-bold px-2 py-0.5 rounded-full bg-amber/20 text-amber border border-amber/40">Branch · ${escapeHtml((c.branch_report || {}).reporting_branch_name || "")}</span>`
       : "");

  const body = root.querySelector("#canvasBody");
  body.innerHTML = `
    <div class="p-4 border-b border-white/5 flex flex-wrap items-start gap-3">
      <div class="min-w-0">
        <div class="flex items-center gap-2">
          <span class="text-[11px] uppercase tracking-wider text-slate-500">Case</span>
          ${sourceChip}
        </div>
        <div class="font-mono text-sm ${statusCls} truncate mt-0.5">${statusText}</div>
      </div>
      <div class="grid grid-cols-2 sm:grid-cols-5 gap-3 ml-auto text-right">
        <div>
          <div class="text-[10px] uppercase text-slate-500">Disputed</div>
          <div class="font-mono text-sm text-gold">GHS ${fmt(s.disputed_amount)}</div>
        </div>
        <div>
          <div class="text-[10px] uppercase text-slate-500">Held in GCB</div>
          <div class="font-mono text-sm text-slate-100">GHS ${fmt(s.held_in_gcb)}</div>
        </div>
        <div>
          <div class="text-[10px] uppercase text-slate-500">Exited GCB</div>
          <div class="font-mono text-sm text-danger">GHS ${fmt(s.exited_gcb)}</div>
        </div>
        <div>
          <div class="text-[10px] uppercase text-slate-500">Secured</div>
          <div class="font-mono text-sm text-ok">GHS ${fmt(s.secured_amount)}</div>
        </div>
        <div>
          <div class="text-[10px] uppercase text-slate-500">Since 1st tx</div>
          <div class="font-mono text-sm text-slate-300">${s.minutes_since_first_transfer || 0}m</div>
        </div>
      </div>
      <div class="w-full flex flex-wrap gap-2 pt-2 border-t border-white/5">
        ${disputedDropdownHtml()}
        ${ROLE() === "supervisor" ? closeButtonHtml() : ""}
        <button id="reportBtn"
                class="ml-auto min-h-[36px] px-3 rounded-lg text-xs bg-white/5 hover:bg-white/10 border border-white/10">
          Generate Case Report
        </button>
      </div>
    </div>
    <div id="ticker" class="hidden px-4 py-2 text-xs font-mono text-gold border-b border-white/5"></div>
    <div id="canvasStage" class="flex-1 overflow-auto p-4 sm:p-6" style="min-height: 400px;"></div>
  `;

  const dd = root.querySelector("#disputedDropdown");
  if (dd) {
    dd.querySelector("summary").addEventListener("click", (e) => {
      e.preventDefault(); dd.toggleAttribute("open");
    });
  }
  root.querySelector("#retraceBtn")?.addEventListener("click", retrace);
  root.querySelector("#closeCaseBtn")?.addEventListener("click", openCloseModal);
  root.querySelector("#reportBtn").addEventListener("click", () =>
    window.ARGUS.generateReport(currentCase));
}

function disputedDropdownHtml() {
  const c = currentCase;
  const chosen = new Set(c.disputed_tx_ids || []);
  const transfers = c.candidate_transfers || [];
  return `
    <details id="disputedDropdown" class="relative">
      <summary class="list-none cursor-pointer select-none min-h-[36px] px-3 py-2 rounded-lg text-xs
                       bg-white/5 hover:bg-white/10 border border-white/10 inline-flex items-center gap-2">
        Disputed transfers (${chosen.size})
        <span class="text-slate-500">▾</span>
      </summary>
      <div class="absolute z-30 mt-2 w-80 max-w-[90vw] bg-navyDeep border border-white/10 rounded-lg p-3 shadow-xl">
        <div class="max-h-64 overflow-y-auto space-y-2">
          ${transfers.length ? transfers.map(t => `
            <label class="flex items-start gap-2 text-xs cursor-pointer hover:bg-white/5 p-1 rounded">
              <input type="checkbox" data-txid="${t.tx_id}" ${chosen.has(t.tx_id) ? "checked" : ""}
                     class="mt-0.5 accent-[#C9962B]">
              <span class="flex-1 min-w-0">
                <span class="block font-mono text-slate-200 truncate">
                  GHS ${fmt(t.amount)} → ${escapeHtml(t.to_name)}
                </span>
                <span class="block text-slate-500 font-mono text-[10px]">
                  ${(t.timestamp || "").replace("T", " ")} · ${escapeHtml(t.channel || "")}
                </span>
              </span>
            </label>
          `).join("") : `<div class="text-slate-500 text-xs py-2">No candidate transfers.</div>`}
        </div>
        <div class="mt-3 flex justify-end">
          <button id="retraceBtn"
                  class="min-h-[36px] px-3 rounded-lg text-xs bg-gold text-ink font-semibold hover:brightness-110">
            Re-trace
          </button>
        </div>
      </div>
    </details>`;
}

function closeButtonHtml() {
  const can = (currentCase.permissions || {}).can_close;
  return `
    <button id="closeCaseBtn"
            class="min-h-[36px] px-3 rounded-lg text-xs border border-white/10
                   ${can ? "bg-ok/20 text-ok hover:bg-ok/30" : "opacity-50 cursor-not-allowed text-slate-500"}"
            ${can ? "" : "disabled title='Pending approvals block closure'"}>
      Close Case
    </button>`;
}

// ---------------------------------------------------------------------------
// canvas
// ---------------------------------------------------------------------------
function renderCanvas() {
  const stage = root?.querySelector("#canvasStage");
  if (!stage) return;
  if (!currentCase) return;

  const nodes = (currentCase.nodes || []);
  const edges = (currentCase.edges || []);

  if (!nodes.length) {
    stage.innerHTML = `
      <div class="flex items-center justify-center p-8 text-center">
        <div>
          <div class="text-gold text-xs uppercase tracking-widest mb-2">No trail</div>
          <p class="text-slate-300 text-sm">This case has no traced nodes.</p>
        </div>
      </div>`;
    return;
  }

  const narrow = window.innerWidth < 900;
  if (narrow) {
    stage.innerHTML = "";
    root.querySelector("#mobileList").classList.remove("hidden");
    renderMobileList();
    return;
  }
  root.querySelector("#mobileList").classList.add("hidden");

  const byHop = {};
  nodes.forEach(n => {
    const h = n.hop ?? 0;
    byHop[h] = byHop[h] || [];
    byHop[h].push(n);
  });

  const hops = Object.keys(byHop).map(Number).sort((a, b) => a - b);
  if (hops.length === 0) {
    stage.innerHTML = `<div class="text-slate-500 text-sm p-4">Trace returned no hops.</div>`;
    return;
  }

  const colWidth = 240, nodeHeight = 168, gapY = 24, gapX = 90;
  const maxColHeight = Math.max(...hops.map(h => byHop[h].length * (nodeHeight + gapY)), 0);
  const width = hops.length * colWidth + (hops.length - 1) * gapX + 40;
  const height = Math.max(maxColHeight + 60, 320);

  const pos = {};
  hops.forEach((h, hi) => {
    const list = byHop[h];
    const totalH = list.length * (nodeHeight + gapY) - gapY;
    const startY = (height - totalH) / 2;
    list.forEach((n, ni) => {
      pos[n.account_id] = {
        x: 20 + hi * (colWidth + gapX),
        y: startY + ni * (nodeHeight + gapY),
        w: colWidth, h: nodeHeight,
      };
    });
  });

  const edgeSvg = edges.map((e, idx) => {
    const a = pos[e.from], b = pos[e.to];
    if (!a || !b) return "";
    const x1 = a.x + a.w, y1 = a.y + a.h / 2;
    const x2 = b.x, y2 = b.y + b.h / 2;
    const mx = (x1 + x2) / 2;
    const path = `M ${x1} ${y1} C ${mx} ${y1}, ${mx} ${y2}, ${x2} ${y2}`;
    const approxLen = Math.hypot(x2 - x1, y2 - y1) + 60;
    const delayMs = 120 + idx * 160;
    const lx = (x1 + x2) / 2, ly = (y1 + y2) / 2 - 14;
    const count = e.transfer_count || 1;
    const label = `GHS ${fmt(e.traced_amount)}${count > 1 ? ` (${count}×)` : ""}`;
    const labelW = 14 + label.length * 7.2;
    const stroke = count > 1 ? "#C9962B" : "#B3472B";
    return `
      <g style="--len:${approxLen};--delay:${delayMs}ms">
        <path d="${path}" fill="none" stroke="${stroke}" stroke-width="${count > 1 ? 3 : 2}"
              class="edge-string edge-draw" opacity="0.85"/>
        <path d="${path}" fill="none" stroke="#F1D9CF" stroke-width="2" class="edge-pulse"
              opacity="0.9" style="--delay:${delayMs + 900}ms"/>
        <g class="edge-label" style="--delay:${delayMs + 300}ms">
          <rect x="${lx - labelW / 2}" y="${ly - 11}" width="${labelW}" height="20" rx="6"
                fill="#0B1220" stroke="${stroke}" opacity="0.9"/>
          <text x="${lx}" y="${ly + 3}" text-anchor="middle" fill="#F1D9CF"
                font-family="JetBrains Mono, monospace" font-size="11">${label}</text>
        </g>
      </g>`;
  }).join("");

  const nodeHtml = nodes.map((n, idx) => {
    const p = pos[n.account_id];
    if (!p) return "";
    const delay = idx * 90;
    const extraClass = n.risk_level === "VICTIM" ? "victim-aura"
                     : n.risk_level === "HIGH" ? "node-glow-high"
                     : n.risk_level === "MEDIUM" ? "node-glow-medium"
                     : n.risk_level === "SUPPRESSED" ? "node-glow-suppress"
                     : n.risk_level === "BOUNDARY" ? "node-glow-boundary"
                     : "";
    return nodeCardHtml(n, p, extraClass, delay);
  }).join("");

  stage.innerHTML = `
    <div class="relative" style="width:${width}px;height:${height}px;">
      <svg class="absolute inset-0 pointer-events-none" width="${width}" height="${height}">${edgeSvg}</svg>
      ${nodeHtml}
    </div>`;

  stage.querySelectorAll("[data-node]").forEach(el => {
    el.addEventListener("click", (e) => {
      if (e.target.closest("button")) return;
      selectedAccount = el.dataset.node;
      renderSelected();
      stage.querySelectorAll("[data-node]").forEach(x => x.classList.remove("ring-2", "ring-gold"));
      el.classList.add("ring-2", "ring-gold");
    });
    el.querySelectorAll("[data-action]").forEach(btn => {
      btn.addEventListener("click", (e) => {
        e.stopPropagation();
        handleAction(el.dataset.node, btn.dataset.action);
      });
    });
  });
  canvasEntranceDone = true;
}

function nodeCardHtml(n, p, extraClass, delay) {
  const riskRing = {
    HIGH: "ring-1 ring-danger/70",
    MEDIUM: "ring-1 ring-amber/70",
    NONE: "ring-1 ring-white/10",
    SUPPRESSED: "ring-1 ring-ok/70",
    VICTIM: "ring-1 ring-gold",
    BOUNDARY: "ring-1 ring-white/20 border-dashed",
  }[n.risk_level] || "ring-1 ring-white/10";

  const riskChip = {
    HIGH: `<span class="text-[10px] uppercase font-bold px-2 py-0.5 rounded-full bg-danger text-white">HIGH</span>`,
    MEDIUM: `<span class="text-[10px] uppercase font-bold px-2 py-0.5 rounded-full bg-amber text-ink">MEDIUM</span>`,
    NONE: `<span class="text-[10px] uppercase font-bold px-2 py-0.5 rounded-full bg-white/10 text-slate-300">NONE</span>`,
    SUPPRESSED: `<span class="text-[10px] uppercase font-bold px-2 py-0.5 rounded-full bg-ok text-white">SUPPRESSED</span>`,
    VICTIM: `<span class="text-[10px] uppercase font-bold px-2 py-0.5 rounded-full bg-gold text-ink">VICTIM</span>`,
    BOUNDARY: `<span class="text-[10px] uppercase font-bold px-2 py-0.5 rounded-full bg-white/10 text-slate-300">BOUNDARY</span>`,
  }[n.risk_level] || "";

  const freezeBadge = freezeBadgeHtml(n);
  const entering = canvasEntranceDone ? "" : " node-enter";

  if (n.is_boundary) {
    return boundaryNodeHtml(n, p, extraClass, entering, delay);
  }

  const transferCount = n.transfer_count || 1;
  const receivedLine = transferCount > 1
    ? `Received <span class="text-slate-200">GHS ${fmt(n.inflow_traced)}</span> <span class="text-amber">(${transferCount} transfers)</span>`
    : `Received <span class="text-slate-200">GHS ${fmt(n.inflow_traced)}</span>`;

  return `
    <div data-node="${n.account_id}"
         class="absolute z-10 hover:z-20 bg-navyDeep/95 backdrop-blur-sm rounded-2xl ${riskRing} ${extraClass}${entering}
                p-4 flex flex-col cursor-pointer hover:bg-navy transition"
         style="left:${p.x}px;top:${p.y}px;width:${p.w}px;height:${p.h}px;--delay:${delay}ms">
      <div class="flex items-start justify-between gap-2">
        <div class="min-w-0">
          <div class="text-sm font-semibold text-white truncate">${escapeHtml(n.name)}</div>
          <div class="text-[11px] font-mono text-slate-400 truncate">${escapeHtml(n.display_number)}</div>
          <div class="text-[10px] text-slate-500 truncate">${escapeHtml(n.branch_name || "")} · ${escapeHtml(n.account_type)}</div>
        </div>
        <div class="flex flex-col items-end gap-1 shrink-0">
          ${riskChip}
          ${freezeBadge}
        </div>
      </div>
      <div class="mt-3 text-[11px] font-mono text-slate-400">
        ${receivedLine}
        <span class="text-slate-600">→</span>
        Held <span class="text-gold">GHS ${fmt(n.estimated_held)}</span>
      </div>
      <div class="mt-2 flex flex-wrap gap-1">
        ${(n.rules || []).map(r => `<span class="text-[10px] px-1.5 py-0.5 rounded bg-white/5 border border-white/10 text-slate-300">${escapeHtml(r.label)}</span>`).join("")}
      </div>
      <div class="mt-auto pt-3 flex flex-wrap gap-1.5">
        ${actionButtonsHtml(n)}
      </div>
    </div>`;
}

function boundaryNodeHtml(n, p, extraClass, entering, delay) {
  const status = n.escalation_status || "unnotified";
  const statusStyle = {
    unnotified:          { border: "border-white/25",         chip: "bg-white/10 text-slate-300",     label: "External — notify partner" },
    notified:            { border: "border-amber/50",         chip: "bg-amber/20 text-amber",         label: "⏳ Partner notified" },
    frozen_by_partner:   { border: "border-ok/60",            chip: "bg-ok/25 text-ok",               label: "✅ Partner froze funds" },
    declined:            { border: "border-danger/60",        chip: "bg-danger/25 text-danger",       label: "⚠ Partner declined" },
    escalated_to_eoco:   { border: "border-ice/60",           chip: "bg-ice/25 text-ice",             label: "🏛 With EOCO" },
  }[status] || { border: "border-white/25", chip: "bg-white/10 text-slate-300", label: "External" };

  const refLine = n.escalation_ref
    ? `<div class="text-[10px] text-slate-500 font-mono mt-1">Ref: ${escapeHtml(n.escalation_ref)}</div>`
    : "";
  const notifiedLine = n.notified_at
    ? `<div class="text-[10px] text-slate-500 font-mono">${(n.notified_at || "").replace("T", " ").slice(0, 16)}</div>`
    : "";

  return `
    <div data-node="${n.account_id}"
         class="absolute z-10 hover:z-20 rounded-2xl border-2 border-dashed ${statusStyle.border} bg-white/5 p-4
                flex flex-col justify-center items-center text-center cursor-pointer backdrop-blur-sm
                ${extraClass}${entering}"
         style="left:${p.x}px;top:${p.y}px;width:${p.w}px;height:${p.h}px;--delay:${delay}ms">
      <div class="text-[11px] uppercase tracking-wider text-slate-400 mb-1">
        ${n.boundary_type === "merchant" ? "Merchant" : "External Bank / MoMo"}
      </div>
      <div class="text-xs text-slate-300 font-mono break-all px-1">${escapeHtml(n.boundary_label || "")}</div>
      <div class="mt-2 font-mono text-gold text-lg">GHS ${fmt(n.inflow_traced)}</div>
      <div class="mt-2 text-[10px] uppercase font-bold px-2 py-0.5 rounded-full ${statusStyle.chip}">
        ${statusStyle.label}
      </div>
      ${refLine}
      ${notifiedLine}
    </div>`;
}

function freezeBadgeHtml(n) {
  const s = n.freeze_status;
  if (s === "frozen")   return `<span class="text-[10px] uppercase font-bold px-2 py-0.5 rounded-full bg-ice text-ink">Locked</span>`;
  if (s === "requested")return `<span class="text-[10px] uppercase font-bold px-2 py-0.5 rounded-full bg-amber text-ink">Pending</span>`;
  if (s === "escalated")return `<span class="text-[10px] uppercase font-bold px-2 py-0.5 rounded-full bg-amber text-ink">Escalated</span>`;
  if (s === "rejected") return `<span class="text-[10px] uppercase font-bold px-2 py-0.5 rounded-full bg-danger text-white">Rejected</span>`;
  if (s === "lifted")   return `<span class="text-[10px] uppercase font-bold px-2 py-0.5 rounded-full bg-white/10 text-slate-300">Lifted</span>`;
  return "";
}

function actionButtonsHtml(n) {
  const baseMap = {
    request_freeze: { label: "Request Freeze", cls: "bg-danger text-white hover:brightness-110" },
    escalate:       { label: "Escalate",       cls: "bg-amber text-ink hover:brightness-110" },
    approve:        { label: "Approve",        cls: "bg-ok text-white hover:brightness-110" },
    reject:         { label: "Reject",         cls: "bg-white/10 hover:bg-white/20 text-slate-200" },
    lift_hold:      { label: "Lift Hold",      cls: "bg-white/10 hover:bg-white/20 text-slate-200" },
  };
  const buttons = (n.allowed_actions || []).map(a => `
    <button data-action="${a}"
            class="min-h-[32px] px-2.5 rounded-lg text-[11px] font-semibold border border-white/10 ${baseMap[a].cls}">
      ${baseMap[a].label}
    </button>`);

  const showBlacklist = (ROLE() === "supervisor")
                     && (n.risk_level === "HIGH" || n.risk_level === "MEDIUM")
                     && n.estimated_held > 0 && !n.is_boundary;

  if (showBlacklist) {
    buttons.push(`
      <button data-action="blacklist"
              class="min-h-[32px] px-2.5 rounded-lg text-[11px] font-semibold border border-white/10 bg-amber text-ink hover:brightness-110">
        Blacklist
      </button>`);
  }
  return buttons.join("");
}

function renderMobileList() {
  if (!root || !currentCase) return;
  const c = currentCase;
  const nodes = [...(c.nodes || [])].sort((a, b) => a.hop - b.hop || a.account_id.localeCompare(b.account_id));
  const html = nodes.map((n, i) => `
    <div class="flex gap-3">
      <div class="flex flex-col items-center pt-3">
        <div class="w-8 h-8 rounded-full bg-navy text-white flex items-center justify-center text-xs font-mono">${n.hop}</div>
        ${i < nodes.length - 1 ? `<div class="w-px flex-1 bg-danger/50 my-1"></div>` : ""}
      </div>
      <div class="flex-1 min-w-0" data-node="${n.account_id}">${nodeCardInline(n)}</div>
    </div>`).join("");
  const ml = root.querySelector("#mobileList");
  if (!ml) return;
  ml.innerHTML = html;
  ml.querySelectorAll("[data-node]").forEach(el => {
    el.addEventListener("click", () => { selectedAccount = el.dataset.node; renderSelected(); });
    el.querySelectorAll("[data-action]").forEach(btn => {
      btn.addEventListener("click", (e) => {
        e.stopPropagation();
        handleAction(el.dataset.node, btn.dataset.action);
      });
    });
  });
}

function nodeCardInline(n) {
  const tmp = document.createElement("div");
  tmp.innerHTML = nodeCardHtml(n, { x: 0, y: 0, w: 0, h: 0 }, "", 0);
  const card = tmp.firstElementChild;
  if (!card) return tmp.innerHTML;
  card.removeAttribute("style");
  card.classList.remove("absolute", "node-enter", "z-10", "hover:z-20");
  return tmp.innerHTML;
}

// ---------------------------------------------------------------------------
// right rail
// ---------------------------------------------------------------------------
function renderPriority() {
  const el = root?.querySelector("#priorityList");
  if (!el) return;
  if (!currentCase || currentCase.status === "Needs triage") {
    el.innerHTML = `<div class="text-slate-500">Case is in triage — pick a transfer to trace.</div>`;
    return;
  }
  const ranked = (currentCase.nodes || [])
    .filter(n => n.priority_rank)
    .sort((a, b) => a.priority_rank - b.priority_rank);
  if (!ranked.length) {
    el.innerHTML = `<div class="text-slate-500">No freezable accounts — money has left GCB or is suppressed.</div>`;
    return;
  }
  el.innerHTML = ranked.map(n => {
    const isHub = (n.downstream_branches || 0) > 1;
    const isStructured = (n.structuring_count || 0) >= 3;
    const extra = [
      isHub ? `<div class="mt-1 text-[10px] text-amber">⚠ Hub: feeds ${n.downstream_branches} downstream hops</div>` : "",
      isStructured ? `<div class="mt-0.5 text-[10px] text-amber">⚠ Structured inflow · ${n.structuring_count} transfers</div>` : "",
    ].join("");
    return `
    <button data-focus="${n.account_id}"
            class="w-full text-left border border-white/10 rounded-lg p-2.5 hover:bg-white/5 transition ${n.priority_rank === 1 ? "rank-one" : ""}">
      <div class="flex items-center gap-2">
        <span class="font-mono text-[11px] w-6 h-6 rounded-full bg-navy text-white flex items-center justify-center">${n.priority_rank}</span>
        <span class="text-sm text-white truncate flex-1">${escapeHtml(n.name)}</span>
        <span class="font-mono text-xs text-gold">GHS ${fmt(n.estimated_held)}</span>
      </div>
      ${n.priority_rank === 1 ? `
        <div class="mt-1.5 inline-block text-[10px] uppercase font-bold px-2 py-0.5 rounded-full bg-gold text-ink">Freeze first</div>
        <div class="text-[11px] text-slate-400 mt-1">${escapeHtml(n.recommendation_reason || "")}</div>
      ` : ""}
      ${extra}
    </button>`;
  }).join("");
  el.querySelectorAll("[data-focus]").forEach(b => b.addEventListener("click", () => {
    selectedAccount = b.dataset.focus;
    renderSelected();
    const target = root.querySelector(`#canvasStage [data-node="${selectedAccount}"]`);
    if (target) {
      target.scrollIntoView({ behavior: "smooth", block: "center", inline: "center" });
      root.querySelectorAll("#canvasStage [data-node]").forEach(x => x.classList.remove("ring-2", "ring-gold"));
      target.classList.add("ring-2", "ring-gold");
    }
  }));
}

function renderSelected() {
  const el = root?.querySelector("#selectedAccount");
  if (!el) return;
  if (!selectedAccount || !currentCase) {
    el.innerHTML = `<span class="text-slate-500">Click a node to inspect.</span>`;
    return;
  }
  const n = (currentCase.nodes || []).find(x => x.account_id === selectedAccount);
  if (!n) {
    el.innerHTML = `<span class="text-slate-500">Account not found.</span>`;
    return;
  }

  if (n.is_boundary) {
    const status = n.escalation_status || "unnotified";
    const statusLabel = {
      unnotified: "External — not yet notified",
      notified: "Partner bank notified",
      frozen_by_partner: "Partner bank froze the funds",
      declined: "Partner declined — escalate to EOCO",
      escalated_to_eoco: "Escalated to EOCO / FIC",
    }[status] || status;
    el.innerHTML = `
      <div class="text-sm font-semibold text-white">${escapeHtml(n.boundary_label || "External account")}</div>
      <div class="text-[10px] uppercase tracking-wider text-slate-500 mt-1">${escapeHtml(n.boundary_type || "external")}</div>
      <div class="mt-2 text-[11px] font-mono text-slate-300">
        Traced in: GHS ${fmt(n.inflow_traced)}
      </div>
      <div class="mt-3 pt-3 border-t border-white/5 text-[11px] text-slate-400 font-mono space-y-0.5">
        <div>Escalation: <span class="text-slate-200">${escapeHtml(statusLabel)}</span></div>
        ${n.escalation_ref ? `<div>Ref: <span class="text-slate-200">${escapeHtml(n.escalation_ref)}</span></div>` : ""}
        ${n.notified_at ? `<div>Notified: <span class="text-slate-200">${(n.notified_at || "").replace("T", " ")}</span></div>` : ""}
      </div>`;
    return;
  }

  const rulesHtml = (n.rules && n.rules.length)
    ? `<ul class="mt-2 space-y-1.5">${n.rules.map(r => `
        <li class="text-[11px]">
          <span class="text-gold font-semibold">${escapeHtml(r.label)}:</span>
          <span class="text-slate-400">${escapeHtml(r.reason)}</span>
        </li>`).join("")}</ul>`
    : `<div class="text-[11px] text-slate-500 mt-2">No rules fired.</div>`;
  const freezeHtml = n.freeze ? `
    <div class="mt-3 pt-3 border-t border-white/5 text-[11px] text-slate-400 font-mono space-y-0.5">
      <div>Status: <span class="text-slate-200">${escapeHtml(n.freeze_status)}</span></div>
      <div>Amount: <span class="text-ice">GHS ${fmt(n.freeze.hold_amount)}</span></div>
      ${n.freeze.requested_by ? `<div>Requested by: <span class="text-slate-200">${escapeHtml(n.freeze.requested_by)}</span></div>` : ""}
    </div>` : "";
  const transferLine = (n.transfer_count || 1) > 1
    ? `<div class="text-[11px] font-mono text-amber mt-1">Received across ${n.transfer_count} transfers</div>`
    : "";
  el.innerHTML = `
    <div class="text-sm font-semibold text-white">${escapeHtml(n.name)}</div>
    <div class="text-[11px] font-mono text-slate-400">${escapeHtml(n.display_number)}</div>
    <div class="text-[10px] text-slate-500">${escapeHtml(n.branch_name || "")} · ${escapeHtml(n.account_type || "")}</div>
    <div class="mt-2 text-[11px] font-mono text-slate-300">
      Received GHS ${fmt(n.inflow_traced)} · Held GHS ${fmt(n.estimated_held)}
    </div>
    ${transferLine}
    ${rulesHtml}
    ${freezeHtml}`;
}

function renderLog() {
  const el = root?.querySelector("#caseLog");
  if (!el) return;
  const tl = (currentCase?.timeline || []);
  if (!tl.length) { el.innerHTML = `<div class="text-slate-500">No entries.</div>`; return; }
  el.innerHTML = [...tl].reverse().map(e => `
    <div class="border-b border-white/5 pb-1">
      <span class="text-slate-500">${(e.ts || "").replace("T"," ")}</span>
      <span class="text-slate-300">${escapeHtml(e.event)}</span>
      ${e.by ? `<span class="text-gold"> — ${escapeHtml(e.by)}</span>` : ""}
    </div>`).join("");
}

// ---------------------------------------------------------------------------
// approvals rail
// ---------------------------------------------------------------------------
async function loadApprovals() {
  const list = root?.querySelector("#approvalsList");
  const badge = root?.querySelector("#approvalsCount");
  if (!list) return;
  let r = null;
  try { r = await api("/api/approvals"); } catch (e) { return; }
  if (unmounted || !r) return;
  const items = r.items || [];
  if (badge) {
    badge.textContent = String(items.length);
    badge.classList.toggle("hidden", items.length === 0);
  }
  if (!items.length) {
    list.innerHTML = `<div class="text-slate-500 text-sm">Nothing awaiting your decision.</div>`;
    return;
  }
  list.innerHTML = items.map(a => `
    <div class="border border-white/10 rounded-lg p-3 hover:bg-white/5 transition">
      <div class="flex items-start justify-between gap-2">
        <div class="min-w-0">
          <div class="text-[10px] uppercase tracking-wider ${a.type === "escalation" ? "text-amber" : "text-danger"}">
            ${a.type === "escalation" ? "Escalation" : "Freeze request"}
          </div>
          <div class="text-sm text-white truncate">${escapeHtml(a.account_name)}</div>
          <div class="text-[10px] font-mono text-slate-500 truncate">${escapeHtml(a.account_display)}</div>
        </div>
        <div class="text-right shrink-0">
          <div class="font-mono text-sm text-ice">GHS ${fmt(a.hold_amount)}</div>
          <div class="text-[10px] uppercase text-slate-500">${escapeHtml(a.risk_level || "")}</div>
        </div>
      </div>
      <div class="mt-2 text-[11px] text-slate-400 font-mono">
        ${escapeHtml(a.case_id)} · ${escapeHtml(a.requested_by)} · ${(a.requested_at || "").replace("T", " ")}
      </div>
      ${a.reason ? `<div class="mt-2 text-[11px] text-slate-400 italic">${escapeHtml(a.reason)}</div>` : ""}
      <div class="mt-3 flex flex-wrap gap-2">
        <button data-approve="${a.case_id}|${a.account_id}"
                class="min-h-[32px] px-3 rounded-lg text-[11px] font-semibold bg-ok text-white hover:brightness-110">Approve</button>
        <button data-reject="${a.case_id}|${a.account_id}"
                class="min-h-[32px] px-3 rounded-lg text-[11px] font-semibold bg-white/10 hover:bg-white/20 text-slate-200">Reject</button>
        <button data-open="${a.case_id}"
                class="min-h-[32px] px-3 rounded-lg text-[11px] font-semibold bg-white/5 hover:bg-white/10 text-slate-300 border border-white/10">Open case</button>
      </div>
    </div>`).join("");

  list.querySelectorAll("[data-approve]").forEach(b => b.addEventListener("click", (e) => {
    e.stopPropagation();
    const [caseId, accountId] = b.dataset.approve.split("|");
    openDecisionModalFromApproval(caseId, accountId, "approve");
  }));
  list.querySelectorAll("[data-reject]").forEach(b => b.addEventListener("click", (e) => {
    e.stopPropagation();
    const [caseId, accountId] = b.dataset.reject.split("|");
    openDecisionModalFromApproval(caseId, accountId, "reject");
  }));
  list.querySelectorAll("[data-open]").forEach(b => b.addEventListener("click", (e) => {
    e.stopPropagation();
    loadCase(b.dataset.open);
  }));
}

async function openDecisionModalFromApproval(caseId, accountId, decision) {
  let c = null;
  try { c = await api(`/api/cases/${caseId}`); } catch (e) { return; }
  if (!c) return;
  const n = (c.nodes || []).find(x => x.account_id === accountId);
  if (!n) { toast("Account not found in case.", "error"); return; }
  currentCase = c;
  selectedAccount = accountId;
  openDecisionModal(n, decision);
}

// ---------------------------------------------------------------------------
// actions
// ---------------------------------------------------------------------------
async function handleAction(accountId, action) {
  if (!currentCase) return;
  const n = (currentCase.nodes || []).find(x => x.account_id === accountId);
  if (!n) return;
  if (action === "request_freeze") return openFreezeModal(n);
  if (action === "escalate")       return openEscalateModal(n);
  if (action === "approve" || action === "reject") return openDecisionModal(n, action);
  if (action === "lift_hold")      return openLiftModal(n);
  if (action === "blacklist")      return openBlacklistModal(n);
}

function openFreezeModal(n) {
  const cap = Number(n.estimated_held) || 0;
  const availableBefore = Number(n.account_balance_before_hold ?? cap * 50);

  openModal(`Request Freeze — ${n.name}`, `
    <p class="text-xs text-slate-400 mb-3">
      Estimated held: <span class="font-mono text-gold">GHS ${fmt(cap)}</span>.
    </p>
    <label class="block text-xs uppercase tracking-wider text-slate-400 mb-1">Hold amount</label>
    <input id="holdAmount" type="number" min="0.01" step="0.01" max="${cap}" value="${cap}"
           class="w-full bg-ink border border-white/10 rounded-lg px-3 py-2 font-mono text-slate-100
                  focus:outline-none focus:border-gold mb-3">
    <label class="block text-xs uppercase tracking-wider text-slate-400 mb-1">Note (optional)</label>
    <textarea id="holdNote" rows="2"
              class="w-full bg-ink border border-white/10 rounded-lg px-3 py-2 text-sm text-slate-100
                     focus:outline-none focus:border-gold"></textarea>

    <div class="mt-3 rounded-lg border border-amber/30 bg-amber/5 p-3">
      <div class="text-[10px] uppercase tracking-wider text-amber mb-2">Freeze preview</div>
      <div class="font-mono text-[11px] text-slate-300 space-y-1">
        <div class="flex justify-between">
          <span class="text-slate-500">Account</span>
          <span id="pv-acct">${escapeHtml(n.display_number)}</span>
        </div>
        <div class="flex justify-between">
          <span class="text-slate-500">Current balance</span>
          <span id="pv-balance">GHS ${fmt(availableBefore)}</span>
        </div>
        <div class="flex justify-between">
          <span class="text-slate-500">This freeze</span>
          <span id="pv-freeze" class="text-gold">GHS ${fmt(cap)}</span>
        </div>
        <div class="flex justify-between border-t border-white/10 pt-1 mt-1">
          <span class="text-slate-500">Remaining available</span>
          <span id="pv-remaining" class="text-ok">GHS ${fmt(availableBefore - cap)}</span>
        </div>
      </div>
      <p class="text-[10px] text-slate-500 mt-2 leading-snug">
        This is a <span class="text-slate-300">scoped legal hold</span>. The account stays open;
        only the frozen amount is reserved. The customer's remaining balance
        continues to be available for normal activity.
      </p>
    </div>

    <div id="modalErr" class="text-danger text-xs mt-2 hidden"></div>
  `, async () => {
    const amount = Number(document.getElementById("holdAmount").value);
    const note = document.getElementById("holdNote").value.trim();
    if (!(amount > 0) || amount > cap + 1e-6)
      return fail(`Hold amount must be between 0.01 and ${fmt(cap)}.`);
    const ok = await postAndRender(`/api/cases/${currentCase.case_id}/freeze-request`,
      { account_id: n.account_id, hold_amount: amount, note: note || undefined });
    if (ok) toast(`Freeze requested for ${n.name}`, "ok");
    return ok;
  });

  const inp = document.getElementById("holdAmount");
  const pvFreeze = document.getElementById("pv-freeze");
  const pvRemaining = document.getElementById("pv-remaining");
  inp?.addEventListener("input", () => {
    const v = Number(inp.value) || 0;
    pvFreeze.textContent = `GHS ${fmt(v)}`;
    pvRemaining.textContent = `GHS ${fmt(Math.max(0, availableBefore - v))}`;
    pvRemaining.className = (availableBefore - v) < 0 ? "text-danger" : "text-ok";
  });
}

function openEscalateModal(n) {
  openModal(`Escalate — ${n.name}`, `
    <p class="text-xs text-slate-400 mb-3">Justification required (20+ chars).</p>
    <textarea id="just" rows="4" minlength="20"
              class="w-full bg-ink border border-white/10 rounded-lg px-3 py-2 text-sm text-slate-100
                     focus:outline-none focus:border-gold"></textarea>
    <div id="modalErr" class="text-danger text-xs mt-2 hidden"></div>
  `, async () => {
    const j = document.getElementById("just").value.trim();
    if (j.length < 20) return fail("Justification must be at least 20 characters.");
    const ok = await postAndRender(`/api/cases/${currentCase.case_id}/escalate`,
      { account_id: n.account_id, justification: j });
    if (ok) toast(`Escalation raised for ${n.name}`, "ok");
    return ok;
  });
}

function openDecisionModal(n, decision) {
  const needReason = decision === "reject";
  openModal(`${decision === "approve" ? "Approve" : "Reject"} — ${n.name}`, `
    ${n.freeze?.requested_by ? `<p class="text-xs text-slate-400 mb-3">Requested by <span class="text-slate-200 font-mono">${escapeHtml(n.freeze.requested_by)}</span>.</p>` : ""}
    <label class="block text-xs uppercase tracking-wider text-slate-400 mb-1">Reason${needReason ? "" : " (recommended)"}</label>
    <textarea id="reason" rows="3"
              class="w-full bg-ink border border-white/10 rounded-lg px-3 py-2 text-sm text-slate-100
                     focus:outline-none focus:border-gold"></textarea>
    <div id="modalErr" class="text-danger text-xs mt-2 hidden"></div>
  `, async () => {
    const reason = document.getElementById("reason").value.trim();
    if (needReason && !reason) return fail("A reason is required to reject.");
    const ok = await postAndRender(`/api/cases/${currentCase.case_id}/freeze-decision`,
      { account_id: n.account_id, decision, reason: reason || undefined });
    if (ok) toast(`Freeze ${decision === "approve" ? "approved" : "rejected"} for ${n.name}`, "ok");
    return ok;
  });
}

function openLiftModal(n) {
  openModal(`Lift Hold — ${n.name}`, `
    <label class="block text-xs uppercase tracking-wider text-slate-400 mb-1">Reason</label>
    <textarea id="reason" rows="3"
              class="w-full bg-ink border border-white/10 rounded-lg px-3 py-2 text-sm text-slate-100
                     focus:outline-none focus:border-gold"></textarea>
    <div id="modalErr" class="text-danger text-xs mt-2 hidden"></div>
  `, async () => {
    const reason = document.getElementById("reason").value.trim();
    if (!reason) return fail("A reason is required.");
    const ok = await postAndRender(`/api/cases/${currentCase.case_id}/lift-hold`,
      { account_id: n.account_id, reason });
    if (ok) toast(`Hold lifted on ${n.name}`, "ok");
    return ok;
  });
}

function openBlacklistModal(n) {
  openModal(`Blacklist ${n.name}?`, `
    <p class="text-xs text-slate-400 mb-3">
      This will add <span class="font-mono text-amber">${escapeHtml(n.display_number)}</span>
      to the mule registry. Any future account opening with this Ghana Card
      will be blocked.
    </p>
    <label class="block text-xs uppercase tracking-wider text-slate-400 mb-1">Note (optional)</label>
    <textarea id="blNote" rows="2"
              class="w-full bg-ink border border-white/10 rounded-lg px-3 py-2 text-sm text-slate-100
                     focus:outline-none focus:border-gold"></textarea>
    <div id="modalErr" class="text-danger text-xs mt-2 hidden"></div>
  `, async () => {
    const note = document.getElementById("blNote").value.trim();
    try {
      await api(`/api/cases/${currentCase.case_id}/blacklist`, {
        method: "POST",
        body: { account_id: n.account_id, note: note || undefined },
      });
      toast(`Blacklisted ${n.name}`, "ok");
      closeModal();
      await loadBlacklist();
      return true;
    } catch (e) {
      return false;
    }
  });
}

function openCloseModal() {
  if (!currentCase) return;
  openModal(`Close ${currentCase.case_id}`, `
    <label class="block text-xs uppercase tracking-wider text-slate-400 mb-1">Outcome</label>
    <select id="outcome"
            class="w-full bg-ink border border-white/10 rounded-lg px-3 py-2 text-sm text-slate-100
                   focus:outline-none focus:border-gold mb-3">
      <option>Funds Secured</option>
      <option>Partially Secured</option>
      <option>Unrecovered</option>
      <option>False Alarm</option>
    </select>
    <label class="block text-xs uppercase tracking-wider text-slate-400 mb-1">Note</label>
    <textarea id="note" rows="3"
              class="w-full bg-ink border border-white/10 rounded-lg px-3 py-2 text-sm text-slate-100
                     focus:outline-none focus:border-gold"></textarea>
    <div id="modalErr" class="text-danger text-xs mt-2 hidden"></div>
  `, async () => {
    const outcome = document.getElementById("outcome").value;
    const note = document.getElementById("note").value.trim();
    if (!note) return fail("A closing note is required.");
    const ok = await postAndRender(`/api/cases/${currentCase.case_id}/close`, { outcome, note });
    if (ok) toast(`Case closed: ${outcome}`, "ok");
    return ok;
  });
}

async function retrace() {
  if (!root || !currentCase) return;
  const chosen = [...root.querySelectorAll("#disputedDropdown input[type=checkbox]:checked")]
    .map(cb => cb.dataset.txid);
  if (!chosen.length) return toast("Select at least one disputed transfer.", "warn");
  try {
    canvasEntranceDone = false;
    const c = await api(`/api/cases/${currentCase.case_id}/retrace`, {
      method: "POST",
      body: { disputed_tx_ids: chosen },
    });
    if (!c) return;
    currentCase = c;
    if (selectedAccount && !(c.nodes || []).some(n => n.account_id === selectedAccount)) {
      selectedAccount = null;
    }
    root.querySelector("#disputedDropdown")?.removeAttribute("open");
    renderCase();
    toast("Case re-traced.", "ok");
  } catch (e) { /* api() toasted */ }
}

async function postAndRender(path, body) {
  let c = null;
  try {
    c = await api(path, { method: "POST", body });
  } catch (e) {
    return false;
  }
  if (!c) return false;
  currentCase = c;
  closeModal();
  renderCase();
  const justFrozen = (currentCase.nodes || []).find(n =>
    n.freeze_status === "frozen" && body.account_id === n.account_id);
  if (justFrozen) pulseNode(justFrozen.account_id);
  if (ROLE() === "supervisor") loadApprovals();
  loadBlacklist();
  return true;
}

function pulseNode(id) {
  const el = root?.querySelector(`#canvasStage [data-node="${id}"]`);
  if (!el) return;
  el.classList.add("pulse-gold");
  setTimeout(() => el.classList.remove("pulse-gold"), 2200);
}

// ---------------------------------------------------------------------------
// ticker / empty / modal helpers
// ---------------------------------------------------------------------------
function showTicker(lines) {
  if (!root) return;
  const body = root.querySelector("#canvasBody");
  if (!body) return;
  root.querySelector("#canvasEmpty").classList.add("hidden");
  body.classList.remove("hidden");
  body.innerHTML = `
    <div class="relative flex-1 flex items-center justify-center">
      <div id="ticker" class="font-mono text-sm text-gold space-y-2"></div>
    </div>`;
  const t = body.querySelector("#ticker");
  if (!t) return;
  lines.forEach((line, i) => {
    setTimeout(() => {
      if (unmounted || !t.isConnected) return;
      const row = document.createElement("div");
      row.textContent = `› ${line}`;
      t.appendChild(row);
    }, i * 260);
  });
}
function hideTicker() {
  root?.querySelector("#ticker")?.remove();
}

function emptyStateHtml() {
  return `
    <div class="max-w-md">
      <div class="text-gold text-xs uppercase tracking-widest mb-2">War Room</div>
      <p class="text-slate-300 text-sm">
        Enter the victim's account number and the amount they reported
        lost. Argus will trace the money hop-by-hop, apply the risk rules,
        and show you which account to freeze first.
      </p>
      <p class="text-slate-500 text-xs mt-3">
        If the amount doesn't match anything, the case lands in triage and
        you pick the transfer to trace.
      </p>
    </div>`;
}

function openModal(title, innerHtml, onConfirm) {
  const back = document.createElement("div");
  back.className = "fixed inset-0 z-50 bg-black/70 backdrop-blur-sm flex items-center justify-center p-4";
  back.innerHTML = `
    <div role="dialog" aria-modal="true"
         class="bg-panel border border-white/10 rounded-2xl max-w-md w-full p-5 shadow-2xl">
      <h3 class="text-sm font-semibold text-white mb-3">${escapeHtml(title)}</h3>
      ${innerHtml}
      <div class="flex gap-2 mt-4">
        <button class="cancel flex-1 min-h-[40px] rounded-lg bg-white/5 hover:bg-white/10 text-sm">Cancel</button>
        <button class="confirm flex-1 min-h-[40px] rounded-lg bg-gold text-ink font-semibold hover:brightness-110 text-sm">Confirm</button>
      </div>
    </div>`;
  back.addEventListener("click", (e) => { if (e.target === back) closeModal(); });
  back.querySelector(".cancel").addEventListener("click", () => closeModal());
  back.querySelector(".confirm").addEventListener("click", async () => {
    const btn = back.querySelector(".confirm");
    if (btn.dataset.busy === "1") return;
    btn.dataset.busy = "1";
    btn.disabled = true;
    try { await onConfirm(back); }
    finally { btn.disabled = false; btn.dataset.busy = ""; }
  });
  const focusables = back.querySelectorAll("input, select, textarea, button");
  if (focusables.length) focusables[0].focus();
  back.addEventListener("keydown", (e) => { if (e.key === "Escape") closeModal(); });
  document.body.appendChild(back);
  window.__argusModal = back;
}
function closeModal() {
  window.__argusModal?.remove();
  window.__argusModal = null;
}
function fail(msg) {
  const el = window.__argusModal?.querySelector("#modalErr");
  if (el) { el.textContent = msg; el.classList.remove("hidden"); }
  return false;
}

function fmt(n) {
  return Number(n || 0).toLocaleString(undefined,
    { minimumFractionDigits: 2, maximumFractionDigits: 2 });
}
function escapeHtml(s) {
  return String(s ?? "").replace(/[&<>"']/g, c =>
    ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", "\"": "&quot;", "'": "&#39;" }[c]));
}

window.addEventListener("resize", () => {
  if (root && currentCase) {
    try { renderCanvas(); } catch (err) { console.error("Canvas resize failed:", err); }
  }
});
