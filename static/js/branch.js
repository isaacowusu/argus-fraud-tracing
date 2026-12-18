// branch.js — the Branch Desk. An operations officer escalates a customer's
// fraud report on the customer's behalf. The Desk is scoped to the caller's
// branch; it never sees trails, freeze data, or other branches' reports.
import { api, toast } from "./api.js";

let root = null;
let unmounted = false;
let lastCheckAccount = null;
let lastCheckNameCheck = null;
let refreshing = false;
let autoRefreshTimer = null;

const BRANCH_CODES = { "206": "Nkawkaw", "201": "Koforidua", "217": "Kibi",
                       "107": "Tema Main", "222": "Aburi" };
const CLASS_CODES  = { "101": "Savings", "141": "Business" };

const $ = (id) => document.getElementById(id);

// ---------------------------------------------------------------------------
// mount
// ---------------------------------------------------------------------------
export async function mountBranch(el) {
  root = el;
  unmounted = false;

  const user = window.ARGUS.user;
  const branchName = user.branch_name || BRANCH_CODES[user.branch_code] || "Branch";
  const branchCode = user.branch_code || "";

  el.innerHTML = `
    <div class="max-w-3xl mx-auto">

      <div class="mb-5">
        <h1 class="text-lg font-semibold text-white">Branch Desk</h1>
        <p class="text-sm text-slate-400">
          ${escapeHtml(branchName)} branch
          <span class="font-mono text-slate-500">· ${escapeHtml(branchCode)}</span>
        </p>
      </div>

      <!-- form card -->
      <div class="bg-panel border border-white/5 rounded-2xl p-5 mb-6">
        <h2 class="text-sm uppercase tracking-wider text-gold font-semibold mb-4">
          Escalate a customer's fraud report
        </h2>

        <div class="space-y-5">

          <div>
            <label for="brAcct" class="block text-xs uppercase tracking-wider text-slate-400 mb-1">
              Account number
            </label>
            <input id="brAcct" inputmode="numeric" autocomplete="off" spellcheck="false"
                   placeholder="2061010028105"
                   class="w-full bg-ink border border-white/10 rounded-lg px-3 py-2.5 min-h-[44px]
                          text-sm font-mono tracking-wide text-slate-100 placeholder:text-slate-500
                          focus:outline-none focus:border-gold tabular-nums"
                   style="letter-spacing: 0.5px">
            <p id="brAcctHelper" class="text-[11px] text-slate-500 mt-1 font-mono"></p>
            <p id="brAcctLookup" class="text-[11px] mt-1 hidden"></p>
          </div>

          <div>
            <label for="brName" class="block text-xs uppercase tracking-wider text-slate-400 mb-1">
              Customer name as stated
            </label>
            <input id="brName" autocomplete="off" spellcheck="false"
                   placeholder="e.g. Ama Boateng"
                   class="w-full bg-ink border border-white/10 rounded-lg px-3 py-2.5 min-h-[44px]
                          text-sm text-slate-100 placeholder:text-slate-500
                          focus:outline-none focus:border-gold">
            <p id="brNameFeedback" class="text-[11px] mt-1 hidden"></p>
            <label id="brNameAckWrap" class="hidden items-start gap-2 mt-2 text-[11px] text-amber cursor-pointer">
              <input type="checkbox" id="brNameAck" class="mt-0.5 accent-[#C9962B]">
              <span>I checked the customer's ID and the difference between the name on the account and the name stated is explained.</span>
            </label>
          </div>

          <div>
            <label for="brAmount" class="block text-xs uppercase tracking-wider text-slate-400 mb-1">
              Amount lost (GHS)
            </label>
            <input id="brAmount" inputmode="decimal" autocomplete="off" spellcheck="false"
                   placeholder="4800"
                   class="w-full bg-ink border border-white/10 rounded-lg px-3 py-2.5 min-h-[44px]
                          text-sm font-mono tracking-wide text-slate-100 placeholder:text-slate-500
                          focus:outline-none focus:border-gold tabular-nums">
            <p id="brAmountPreview" class="text-[11px] text-slate-500 mt-1 font-mono"></p>
          </div>

          <div>
            <label for="brPhone" class="block text-xs uppercase tracking-wider text-slate-400 mb-1">
              Customer contact number (optional)
            </label>
            <input id="brPhone" inputmode="numeric" autocomplete="off" spellcheck="false"
                   placeholder="0200000000"
                   class="w-full bg-ink border border-white/10 rounded-lg px-3 py-2.5 min-h-[44px]
                          text-sm font-mono tracking-wide text-slate-100 placeholder:text-slate-500
                          focus:outline-none focus:border-gold">
          </div>

          <label class="flex items-start gap-3 text-sm text-slate-200 cursor-pointer">
            <input type="checkbox" id="brIdVerified" class="mt-0.5 accent-[#C9962B]">
            <span>I verified the customer's identity (valid ID sighted).</span>
          </label>

          <div class="flex items-center gap-3">
            <button id="brSubmit"
                    class="min-h-[44px] px-5 rounded-lg bg-gold text-ink font-semibold
                           hover:brightness-110 transition disabled:opacity-60 disabled:cursor-not-allowed"
                    disabled>
              Escalate to Argus
            </button>
            <span id="brSubmitHint" class="text-[11px] text-slate-500"></span>
          </div>

          <div id="brError" class="text-danger text-sm hidden"></div>
        </div>
      </div>

      <div id="brConfirm" class="hidden bg-panel border border-ok/40 rounded-2xl p-5 mb-6"></div>

      <div class="bg-panel border border-white/5 rounded-2xl overflow-hidden">
        <div class="p-4 flex items-center gap-3 border-b border-white/5">
          <h2 class="text-sm uppercase tracking-wider text-gold font-semibold">Reports from this branch</h2>
          <div class="flex-1"></div>
          <button id="brRefresh"
                  class="min-h-[36px] px-3 rounded-lg text-xs bg-white/5 hover:bg-white/10 border border-white/10">
            Refresh
          </button>
        </div>
        <div id="brList" class="p-4">
          <div class="text-slate-500 text-sm">Loading…</div>
        </div>
      </div>

      <div id="brDetail" class="mt-4"></div>
    </div>
  `;

  wireForm();
  await loadList();
  startAutoRefresh();
}

export function unmountBranch() {
  unmounted = true;
  stopAutoRefresh();
  root = null;
}

// ---------------------------------------------------------------------------
// form
// ---------------------------------------------------------------------------
function wireForm() {
  const acct = $("brAcct");
  const name = $("brName");
  const amount = $("brAmount");
  const phone = $("brPhone");
  const idChk = $("brIdVerified");
  const nameAck = $("brNameAck");

  acct.addEventListener("input", () => {
    acct.value = acct.value.replace(/\D/g, "").slice(0, 13);
    updateAcctHelper();
    if (acct.value !== lastCheckAccount) {
      $("brAcctLookup").classList.add("hidden");
      lastCheckAccount = null;
      lastCheckNameCheck = null;
      $("brNameFeedback").classList.add("hidden");
      $("brNameAckWrap").classList.add("hidden");
      $("brNameAckWrap").classList.remove("flex");
      nameAck.checked = false;
    }
    updateSubmit();
    if (acct.value.length === 13 && name.value.trim().length >= 2) {
      runCheck();
    }
  });

  name.addEventListener("input", () => {
    if (acct.value !== lastCheckAccount) return;
    updateSubmit();
  });
  name.addEventListener("blur", () => {
    if (acct.value.length === 13 && name.value.trim().length >= 2) {
      runCheck();
    }
  });

  amount.addEventListener("input", () => {
    let v = amount.value.replace(/[^\d.]/g, "");
    const parts = v.split(".");
    if (parts.length > 2) v = parts[0] + "." + parts.slice(1).join("");
    if (parts[1] != null && parts[1].length > 2) v = parts[0] + "." + parts[1].slice(0, 2);
    amount.value = v;
    updateAmountPreview();
    updateSubmit();
  });

  phone.addEventListener("input", () => {
    phone.value = phone.value.replace(/\D/g, "").slice(0, 10);
    updateSubmit();
  });

  idChk.addEventListener("change", updateSubmit);
  nameAck.addEventListener("change", updateSubmit);

  $("brSubmit").addEventListener("click", submit);
  $("brRefresh").addEventListener("click", loadList);
}

function updateAcctHelper() {
  const v = $("brAcct").value || "";
  const el = $("brAcctHelper");
  if (!v) { el.textContent = ""; return; }
  if (v.length < 3) { el.textContent = `${v.length}/13`; return; }
  const branch = BRANCH_CODES[v.slice(0, 3)];
  if (!branch) { el.textContent = `${v.length}/13 · unknown branch`; return; }
  if (v.length < 6) { el.textContent = `${v.length}/13 · ${branch}`; return; }
  const cls = CLASS_CODES[v.slice(3, 6)];
  if (!cls) { el.textContent = `${v.length}/13 · ${branch} · unknown class`; return; }
  if (v.length < 13) {
    el.textContent = `${v.length}/13 · ${branch} · ${cls} · ${13 - v.length} digits to go`;
    return;
  }
  el.textContent = `${branch} · ${cls}`;
}

function updateAmountPreview() {
  const el = $("brAmountPreview");
  const v = $("brAmount").value;
  if (!v) { el.textContent = ""; return; }
  const n = Number(v);
  if (!isFinite(n)) { el.textContent = ""; return; }
  el.textContent = "GHS " + n.toLocaleString(undefined,
    { minimumFractionDigits: 2, maximumFractionDigits: 2 });
}

function updateSubmit() {
  const acctOk = ($("brAcct").value || "").length === 13;
  const nameOk = ($("brName").value || "").trim().length >= 2;
  const amt = $("brAmount").value;
  const amtOk = /^\d{1,7}(\.\d{1,2})?$/.test(amt)
    && Number(amt) > 0 && Number(amt) <= 1000000;
  const idOk = $("brIdVerified").checked;
  const nameCheck = lastCheckNameCheck;
  const needAck = (nameCheck && nameCheck !== "match");
  const ackOk = !needAck || $("brNameAck").checked;

  const allOk = acctOk && nameOk && amtOk && idOk && ackOk;
  $("brSubmit").disabled = !allOk;
  const hint = $("brSubmitHint");
  if (allOk) {
    hint.textContent = "";
  } else if (!acctOk) {
    hint.textContent = "Enter a 13-digit account number.";
  } else if (!nameOk) {
    hint.textContent = "Enter the customer's name as stated.";
  } else if (!amtOk) {
    hint.textContent = "Enter the amount lost (up to 1,000,000.00).";
  } else if (!idOk) {
    hint.textContent = "Tick the ID-verified box to continue.";
  } else if (needAck && !ackOk) {
    hint.textContent = "Tick the ID-check acknowledgement to continue.";
  } else {
    hint.textContent = "";
  }
}

async function runCheck() {
  const acct = $("brAcct").value;
  const name = $("brName").value.trim();
  if (acct.length !== 13 || name.length < 2) return;

  const lookup = $("brAcctLookup");
  try {
    const r = await api("/api/branch/reports/check", {
      method: "POST",
      body: { account_number: acct, customer_name: name },
    });
    if (unmounted || !r) return;
    lastCheckAccount = acct;
    lastCheckNameCheck = r.name_check;

    if (!r.account_found) {
      lookup.className = "text-[11px] mt-1 text-danger";
      lookup.textContent = "Account not found.";
      lookup.classList.remove("hidden");
    } else {
      lookup.className = "text-[11px] mt-1 text-ok";
      lookup.textContent = `Account found — ${r.branch_name} — ${r.class_name}`;
      lookup.classList.remove("hidden");
    }

    const nf = $("brNameFeedback");
    const ackWrap = $("brNameAckWrap");
    if (!r.account_found) {
      nf.classList.add("hidden");
      ackWrap.classList.add("hidden");
      ackWrap.classList.remove("flex");
    } else if (r.name_check === "match") {
      nf.className = "text-[11px] mt-1 text-ok";
      nf.textContent = "Name matches the account holder.";
      nf.classList.remove("hidden");
      ackWrap.classList.add("hidden");
      ackWrap.classList.remove("flex");
    } else if (r.name_check === "partial") {
      nf.className = "text-[11px] mt-1 text-amber";
      nf.textContent = "Partial name match. Tick the ID-check box below to continue.";
      nf.classList.remove("hidden");
      ackWrap.classList.add("flex");
      ackWrap.classList.remove("hidden");
    } else {
      nf.className = "text-[11px] mt-1 text-amber";
      nf.textContent = "Name does not match the account holder. Tick the ID-check box below to continue.";
      nf.classList.remove("hidden");
      ackWrap.classList.add("flex");
      ackWrap.classList.remove("hidden");
    }
  } catch (e) {
    if (e.status === 429) {
      lookup.className = "text-[11px] mt-1 text-danger";
      lookup.textContent = "Too many checks. Try again later.";
      lookup.classList.remove("hidden");
    }
  }
  updateSubmit();
}

async function submit() {
  const err = $("brError");
  err.classList.add("hidden");
  const btn = $("brSubmit");
  btn.disabled = true;

  const body = {
    account_number: $("brAcct").value,
    customer_name: $("brName").value.trim(),
    reported_amount: $("brAmount").value,
    id_verified: $("brIdVerified").checked,
  };
  const phone = $("brPhone").value.trim();
  if (phone) body.customer_phone = phone;
  if (lastCheckNameCheck && lastCheckNameCheck !== "match") {
    body.name_check_ack = $("brNameAck").checked;
  }

  try {
    const r = await api("/api/branch/reports", { method: "POST", body });
    if (unmounted || !r) return;
    renderConfirmation(r, {
      branch_name: window.ARGUS.user.branch_name
                 || BRANCH_CODES[window.ARGUS.user.branch_code]
                 || "Branch",
      officer: window.ARGUS.user.name,
      account: $("brAcct").value,
      amount: Number($("brAmount").value || 0),
    });
    // reset form
    $("brAcct").value = "";
    $("brName").value = "";
    $("brAmount").value = "";
    $("brPhone").value = "";
    $("brIdVerified").checked = false;
    $("brNameAck").checked = false;
    $("brNameFeedback").classList.add("hidden");
    $("brNameAckWrap").classList.add("hidden");
    $("brNameAckWrap").classList.remove("flex");
    $("brAcctLookup").classList.add("hidden");
    $("brAcctHelper").textContent = "";
    $("brAmountPreview").textContent = "";
    lastCheckAccount = null;
    lastCheckNameCheck = null;
    updateSubmit();
    await loadList();
  } catch (e) {
    if (e.status === 429) {
      err.textContent = "Too many reports. Try again later.";
      err.classList.remove("hidden");
    } else if (e.status === 409 && e.data && e.data.reference) {
      err.textContent = `A case already exists for this transfer (${e.data.reference}).`;
      err.classList.remove("hidden");
    } else if (e.status === 422) {
      err.textContent = e.message || "Please check the form and try again.";
      err.classList.remove("hidden");
    }
    updateSubmit();
  }
}

function renderConfirmation(r, ctx) {
  const box = $("brConfirm");
  const when = (r.submitted_at || "").replace("T", " ");
  const masked = maskAccount(ctx.account);
  box.classList.remove("hidden");
  box.innerHTML = `
    <div class="flex items-start gap-3 mb-4">
      <div class="text-ok text-2xl leading-none">✓</div>
      <div class="min-w-0">
        <div class="text-sm text-white font-semibold">Report received</div>
        <div class="text-xs text-slate-400">Give this reference to the customer.</div>
      </div>
    </div>

    <div class="text-3xl font-mono font-bold text-gold tracking-wider mb-3">
      ${escapeHtml(r.reference)}
    </div>

    <div class="text-xs text-slate-400 mb-4">
      Status: <span class="text-slate-200">${escapeHtml(r.status_label)}</span>
      ${r.amount_check ? ` · Amount check: <span class="text-slate-200">${escapeHtml(r.amount_check.status)}</span>` : ""}
    </div>

    <div class="flex flex-wrap gap-2">
      <button id="brPrint" class="min-h-[40px] px-4 rounded-lg bg-white/5 hover:bg-white/10 border border-white/10 text-sm">
        Print acknowledgement slip
      </button>
      <button id="brAnother" class="min-h-[40px] px-4 rounded-lg bg-gold text-ink text-sm font-semibold hover:brightness-110">
        Report another
      </button>
    </div>
  `;

  $("brPrint").addEventListener("click", () => {
    printSlip({
      reference: r.reference,
      when,
      branch_name: ctx.branch_name,
      officer: ctx.officer,
      account_masked: masked,
      reported_amount: r.reported_amount != null ? r.reported_amount : ctx.amount,
    });
  });

  $("brAnother").addEventListener("click", () => {
    box.classList.add("hidden");
    $("brAcct").focus();
  });
}

// ---------------------------------------------------------------------------
// reports list
// ---------------------------------------------------------------------------
async function loadList() {
  const el = $("brList");
  if (refreshing) return;
  refreshing = true;
  try {
    const r = await api("/api/branch/reports?limit=50");
    if (unmounted || !r) return;
    renderList(r.items || []);
  } catch (_e) {
    el.innerHTML = `<div class="text-danger text-sm">Could not load reports.</div>`;
  } finally {
    refreshing = false;
  }
}

function renderList(items) {
  const el = $("brList");
  if (!items.length) {
    el.innerHTML = `<div class="text-slate-500 text-sm py-6 text-center">
      No reports from this branch yet.
    </div>`;
    return;
  }

  el.innerHTML = `
    <table class="w-full text-sm">
      <thead class="text-[10px] uppercase tracking-wider text-slate-500">
        <tr>
          <th class="text-left py-2">Reference</th>
          <th class="text-left py-2 hidden md:table-cell">Time</th>
          <th class="text-left py-2 hidden md:table-cell">Customer</th>
          <th class="text-left py-2 hidden lg:table-cell">Account</th>
          <th class="text-right py-2">Amount</th>
          <th class="text-left py-2 hidden lg:table-cell">Status</th>
        </tr>
      </thead>
      <tbody>
        ${items.map(it => `
          <tr class="border-t border-white/5 hover:bg-white/5 cursor-pointer" data-ref="${escapeHtml(it.reference)}">
            <td class="py-2 font-mono text-xs text-white">${escapeHtml(it.reference)}</td>
            <td class="py-2 hidden md:table-cell text-[11px] font-mono text-slate-500">${escapeHtml((it.submitted_at||"").replace("T"," "))}</td>
            <td class="py-2 hidden md:table-cell text-slate-200 truncate max-w-[180px]">${escapeHtml(it.customer_name || "—")}</td>
            <td class="py-2 hidden lg:table-cell font-mono text-xs text-slate-400">${escapeHtml(it.account_masked || "")}</td>
            <td class="py-2 text-right font-mono text-xs text-gold">GHS ${fmt(it.reported_amount)}</td>
            <td class="py-2 hidden lg:table-cell text-[11px] text-slate-300">${escapeHtml(it.status_label || "")}</td>
          </tr>
        `).join("")}
      </tbody>
    </table>
  `;

  el.querySelectorAll("[data-ref]").forEach(tr => {
    tr.addEventListener("click", () => openDetail(tr.dataset.ref));
  });
}

async function openDetail(reference) {
  const el = $("brDetail");
  el.innerHTML = `<div class="bg-panel border border-white/5 rounded-2xl p-4 text-slate-500 text-sm">Loading…</div>`;
  try {
    const r = await api(`/api/branch/reports/${encodeURIComponent(reference)}`);
    if (unmounted || !r) { el.innerHTML = ""; return; }
    el.innerHTML = `
      <div class="bg-panel border border-white/5 rounded-2xl p-4">
        <div class="flex items-center gap-3 mb-3">
          <h3 class="text-sm uppercase tracking-wider text-gold font-semibold">Report ${escapeHtml(r.reference)}</h3>
          <div class="flex-1"></div>
          <button id="brCloseDetail"
                  class="min-h-[32px] px-3 rounded-lg text-xs bg-white/5 hover:bg-white/10 border border-white/10">
            Close
          </button>
        </div>
        <div class="grid grid-cols-1 sm:grid-cols-2 gap-3 text-xs text-slate-300">
          <div><span class="text-slate-500">Submitted:</span> ${escapeHtml((r.submitted_at||"").replace("T"," "))}</div>
          <div><span class="text-slate-500">Submitted by:</span> ${escapeHtml(r.submitted_by || "—")}</div>
          <div><span class="text-slate-500">Customer:</span> ${escapeHtml(r.customer_name || "—")}</div>
          <div><span class="text-slate-500">Account:</span> <span class="font-mono">${escapeHtml(r.account_masked || "")}</span></div>
          <div><span class="text-slate-500">Amount:</span> GHS ${fmt(r.reported_amount)}</div>
          <div><span class="text-slate-500">Status:</span> ${escapeHtml(r.status_label || "")}</div>
        </div>
        ${(r.timeline && r.timeline.length) ? `
          <div class="mt-4 pt-3 border-t border-white/5">
            <div class="text-[10px] uppercase tracking-wider text-slate-500 mb-2">Timeline</div>
            <ul class="space-y-1.5 text-xs font-mono text-slate-400">
              ${r.timeline.map(t => `
                <li>
                  <span class="text-slate-500">${escapeHtml((t.ts||"").replace("T"," "))}</span>
                  ${escapeHtml(t.event)}
                </li>`).join("")}
            </ul>
          </div>` : ""}
      </div>
    `;
    $("brCloseDetail").addEventListener("click", () => { el.innerHTML = ""; });
  } catch (e) {
    if (e.status === 404) {
      el.innerHTML = `<div class="bg-panel border border-white/5 rounded-2xl p-4 text-slate-500 text-sm">
        Report not found for your branch.
      </div>`;
    } else {
      el.innerHTML = `<div class="bg-panel border border-danger/40 rounded-2xl p-4 text-danger text-sm">
        Could not load report.
      </div>`;
    }
  }
}

function startAutoRefresh() {
  stopAutoRefresh();
  autoRefreshTimer = setInterval(() => {
    if (document.visibilityState === "visible") loadList();
  }, 15000);
}
function stopAutoRefresh() {
  if (autoRefreshTimer) clearInterval(autoRefreshTimer);
  autoRefreshTimer = null;
}

// ---------------------------------------------------------------------------
// print slip
// ---------------------------------------------------------------------------
function printSlip(d) {
  const root = document.getElementById("print-root");
  root.innerHTML = `
    <div class="print-slip">
      <div style="display:flex;align-items:center;gap:10px;">
        <img src="/static/logo.png" alt="GCB" width="60" height="40"
             style="display:block;object-fit:contain">
        <h1>Fraud report — acknowledgement</h1>
      </div>

      <div class="slip-rule"></div>

      <div class="slip-ref">${escapeHtml(d.reference)}</div>
      <div style="font-size:12px;color:#555;">Please keep this reference.</div>

      <div class="slip-rule"></div>

      <table>
        <tr><td class="k">Date and time</td><td>${escapeHtml(d.when)}</td></tr>
        <tr><td class="k">Branch</td><td>${escapeHtml(d.branch_name)}</td></tr>
        <tr><td class="k">Officer</td><td>${escapeHtml(d.officer)}</td></tr>
        <tr><td class="k">Account</td><td>${escapeHtml(d.account_masked)}</td></tr>
        <tr><td class="k">Reported amount</td><td>GHS ${fmt(d.reported_amount)}</td></tr>
      </table>

      <div class="slip-rule"></div>

      <div class="slip-foot">
        <div>GCB will never ask for your PIN.</div>
        <div>Acknowledgement of a report — not confirmation of recovery.</div>
      </div>
    </div>
  `;
  window.print();
  setTimeout(() => { root.innerHTML = ""; }, 800);
}

// ---------------------------------------------------------------------------
// helpers
// ---------------------------------------------------------------------------
function maskAccount(acct) {
  const s = String(acct || "");
  if (s.length === 13 && /^\d+$/.test(s)) return s.slice(0, 3) + "******" + s.slice(-4);
  return s;
}
function fmt(n) {
  return Number(n || 0).toLocaleString(undefined,
    { minimumFractionDigits: 2, maximumFractionDigits: 2 });
}
function escapeHtml(s) {
  return String(s ?? "").replace(/[&<>"']/g, c =>
    ({ "&":"&amp;","<":"&lt;",">":"&gt;","\"":"&quot;","'":"&#39;" }[c]));
}
