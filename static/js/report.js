// report.js — generate the print view of a case and trigger window.print().
import { api } from "./api.js";

export async function generateReport(caseObj) {
  if (!caseObj) return;
  try { await api(`/api/cases/${caseObj.case_id}/report-log`, { method: "POST" }); }
  catch (_) { /* non-fatal */ }

  const root = document.getElementById("print-root");
  root.innerHTML = renderHtml(caseObj);

  await new Promise(r => setTimeout(r, 60));
  window.print();
  setTimeout(() => { root.innerHTML = ""; }, 800);
}

function acOf(c) {
  const ac = c.amount_check;
  if (!ac) return null;
  if (typeof ac === "string") return { status: ac };
  return ac;
}

function renderHtml(c) {
  const u = window.ARGUS.user;
  const now = new Date().toISOString().slice(0, 16).replace("T", " ");
  const s = c.summary;
  const ac = acOf(c);

  const sourceLine = sourceLabel(c);

  const summaryRows = [
    ["Case", `${c.case_id} — ${c.status}` + (c.outcome ? ` · ${c.outcome}` : "")],
    ["Source", sourceLine],
    c.branch_report ? ["Reporting branch", c.branch_report.reporting_branch_name || "—"] : null,
    c.branch_report ? ["Submitted by", `${c.branch_report.submitted_by_name || c.branch_report.submitted_by} (${c.branch_report.submitted_by_role})`] : null,
    c.branch_report ? ["Customer name given", c.branch_report.customer_name_given || "—"] : null,
    c.branch_report ? ["Name check", c.branch_report.name_check_status || "—"] : null,
    c.branch_report ? ["ID verified", c.branch_report.id_verified ? "Yes" : "No"] : null,
    c.reporter_phone_masked ? ["Reporter phone", c.reporter_phone_masked] : null,
    ["Opened", c.opened_at.replace("T", " ") + " by " + (c.opened_by || "—")],
    c.closed_at ? ["Closed", c.closed_at.replace("T", " ") + " by " + (c.closed_by || "—")] : null,
    ["Victim", `${c.victim.name} · ${c.victim.account_id} · ${c.victim.branch_name || ""}`],
    ["Reported amount", c.reported_amount != null ? "GHS " + fmt(c.reported_amount) : "—"],
    ["Amount check", ac ? amountCheckText(ac, c) : "—"],
    ["Disputed amount", "GHS " + fmt(s.disputed_amount)],
    ["Held in GCB", "GHS " + fmt(s.held_in_gcb)],
    ["Exited GCB", "GHS " + fmt(s.exited_gcb)],
    ["Secured", "GHS " + fmt(s.secured_amount)],
    ["Freezable", "GHS " + fmt(s.freezable_amount)],
    ["Escalation-only", "GHS " + fmt(s.escalation_only_amount)],
    ["Minutes since first transfer", s.minutes_since_first_transfer],
  ].filter(Boolean);

  return `
    <header style="border-bottom:2px solid #C9962B; padding-bottom:8px; margin-bottom:16px;">
      <div style="display:flex; align-items:center; gap:10px;">
        <img src="/static/logo.png" alt="GCB" width="60" height="40"
             style="display:block;object-fit:contain">
        <div>
          <div style="font-size:18px;font-weight:bold;">ARGUS — Case Report</div>
          <div style="font-size:11px;color:#555;">Generated ${escape(now)}</div>
        </div>
      </div>
    </header>

    <section>
      <h2 style="font-size:13px; text-transform:uppercase; letter-spacing:1px; color:#C9962B;
                 border-bottom:1px solid #ddd; padding-bottom:4px;">Case summary</h2>
      <table style="width:100%; border-collapse:collapse; font-size:12px;">
        ${summaryRows.map(([k, v]) => `
          <tr>
            <td style="padding:3px 6px; color:#555; width:40%;">${escape(k)}</td>
            <td style="padding:3px 6px; font-family:'JetBrains Mono',monospace;">${escape(String(v))}</td>
          </tr>`).join("")}
      </table>
    </section>

    ${c.status === "Needs triage" ? triageSection(c) : ""}

    <section style="margin-top:20px;">
      <h2 style="font-size:13px; text-transform:uppercase; letter-spacing:1px; color:#C9962B;
                 border-bottom:1px solid #ddd; padding-bottom:4px;">Disputed transfers</h2>
      <table style="width:100%; border-collapse:collapse; font-size:12px;">
        <thead>
          <tr style="background:#f3f0e9;">
            <th style="text-align:left;padding:4px 6px;">TX</th>
            <th style="text-align:left;padding:4px 6px;">To</th>
            <th style="text-align:right;padding:4px 6px;">Amount (GHS)</th>
            <th style="text-align:left;padding:4px 6px;">Time</th>
            <th style="text-align:left;padding:4px 6px;">Channel</th>
          </tr>
        </thead>
        <tbody>
          ${(c.candidate_transfers || []).filter(t => (c.disputed_tx_ids || []).includes(t.tx_id)).map(t => `
            <tr>
              <td style="padding:3px 6px;font-family:'JetBrains Mono',monospace;">${escape(t.tx_id)}</td>
              <td style="padding:3px 6px;">${escape(t.to_name)} <span style="color:#888;">${escape(t.to)}</span></td>
              <td style="padding:3px 6px;text-align:right;font-family:'JetBrains Mono',monospace;">${fmt(t.amount)}</td>
              <td style="padding:3px 6px;font-family:'JetBrains Mono',monospace;">${escape(t.timestamp.replace("T"," "))}</td>
              <td style="padding:3px 6px;">${escape(t.channel)}</td>
            </tr>`).join("")}
        </tbody>
      </table>
    </section>

    <section style="margin-top:20px;">
      <h2 style="font-size:13px; text-transform:uppercase; letter-spacing:1px; color:#C9962B;
                 border-bottom:1px solid #ddd; padding-bottom:4px;">Trace</h2>
      <table style="width:100%; border-collapse:collapse; font-size:12px;">
        <thead>
          <tr style="background:#f3f0e9;">
            <th style="text-align:left;padding:4px 6px;">Hop</th>
            <th style="text-align:left;padding:4px 6px;">From</th>
            <th style="text-align:left;padding:4px 6px;">To</th>
            <th style="text-align:right;padding:4px 6px;">Traced (GHS)</th>
            <th style="text-align:left;padding:4px 6px;">Time</th>
          </tr>
        </thead>
        <tbody>
          ${(c.edges || []).map(e => {
            const f = (c.nodes || []).find(n => n.account_id === e.from) || {};
            const t = (c.nodes || []).find(n => n.account_id === e.to)   || {};
            return `
              <tr>
                <td style="padding:3px 6px;">${e.hop}</td>
                <td style="padding:3px 6px;">${escape(f.name || e.from)} <span style="color:#888;font-family:'JetBrains Mono',monospace;">${escape(f.display_number || e.from)}</span></td>
                <td style="padding:3px 6px;">${escape(t.name || e.to)} <span style="color:#888;font-family:'JetBrains Mono',monospace;">${escape(t.display_number || e.to)}</span></td>
                <td style="padding:3px 6px;text-align:right;font-family:'JetBrains Mono',monospace;">${fmt(e.traced_amount)}</td>
                <td style="padding:3px 6px;font-family:'JetBrains Mono',monospace;">${escape(e.timestamp.replace("T"," "))}</td>
              </tr>`;
          }).join("")}
        </tbody>
      </table>
    </section>

    <section style="margin-top:20px; page-break-inside:avoid;">
      <h2 style="font-size:13px; text-transform:uppercase; letter-spacing:1px; color:#C9962B;
                 border-bottom:1px solid #ddd; padding-bottom:4px;">Accounts</h2>
      <table style="width:100%; border-collapse:collapse; font-size:12px;">
        <thead>
          <tr style="background:#f3f0e9;">
            <th style="text-align:left;padding:4px 6px;">Account</th>
            <th style="text-align:left;padding:4px 6px;">Name / branch</th>
            <th style="text-align:right;padding:4px 6px;">Held (GHS)</th>
            <th style="text-align:left;padding:4px 6px;">Risk</th>
            <th style="text-align:left;padding:4px 6px;">Rules</th>
          </tr>
        </thead>
        <tbody>
          ${(c.nodes || []).map(n => `
            <tr>
              <td style="padding:3px 6px;font-family:'JetBrains Mono',monospace;">${escape(n.display_number || n.account_id)}</td>
              <td style="padding:3px 6px;">
                ${escape(n.name)}
                ${n.branch_name ? `<span style="color:#888;"> · ${escape(n.branch_name)}</span>` : ""}
              </td>
              <td style="padding:3px 6px;text-align:right;font-family:'JetBrains Mono',monospace;">${fmt(n.estimated_held)}</td>
              <td style="padding:3px 6px;">${escape(n.risk_level || "")}</td>
              <td style="padding:3px 6px;">
                ${(n.rules || []).map(r => escape(r.label) + " — " + escape(r.reason)).join("<br>")}
              </td>
            </tr>`).join("")}
        </tbody>
      </table>
    </section>

    <section style="margin-top:20px; page-break-inside:avoid;">
      <h2 style="font-size:13px; text-transform:uppercase; letter-spacing:1px; color:#C9962B;
                 border-bottom:1px solid #ddd; padding-bottom:4px;">Freeze requests &amp; decisions</h2>
      ${freezeSection(c)}
    </section>

    <section style="margin-top:20px;">
      <h2 style="font-size:13px; text-transform:uppercase; letter-spacing:1px; color:#C9962B;
                 border-bottom:1px solid #ddd; padding-bottom:4px;">Case timeline</h2>
      <table style="width:100%; border-collapse:collapse; font-size:12px;">
        <tbody>
          ${(c.timeline || []).map(e => `
            <tr>
              <td style="padding:3px 6px;width:180px;font-family:'JetBrains Mono',monospace;">
                ${escape((e.ts || "").replace("T"," "))}
              </td>
              <td style="padding:3px 6px;">${escape(e.event)}</td>
              <td style="padding:3px 6px;color:#666;">${escape(e.by || "")} ${e.role ? "(" + escape(e.role) + ")" : ""}</td>
            </tr>`).join("")}
        </tbody>
      </table>
    </section>

    <footer style="margin-top:36px; font-size:11px; color:#666; border-top:1px solid #ddd; padding-top:8px;">
      <div>Prepared by ${escape(u.name)} (${escape(u.role)}) at ${escape(now)}</div>
      <div style="margin-top:4px;">Formatted summary of prototype data — not a legal document.</div>
    </footer>
  `;
}

function sourceLabel(c) {
  if (c.source === "ussd")   return "USSD *442#";
  if (c.source === "branch") return "Branch Desk";
  return "Staff";
}

function amountCheckText(ac, c) {
  const st = ac.status;
  const rep = c.reported_amount != null ? "GHS " + fmt(c.reported_amount) : "—";
  if (st === "exact") {
    const n = (ac.tx_ids || []).length;
    return `Exact — reported ${rep} matches ${n} transfer${n === 1 ? "" : "s"}` +
           (ac.ambiguous ? " (multiple transfers share this amount)" : "");
  }
  if (st === "combination") {
    return `Combination — ${(ac.tx_ids || []).length} transfers total GHS ${fmt(ac.matched_total)}`;
  }
  if (st === "manual") {
    return `Manual — selected GHS ${fmt(ac.matched_total)}, reported ${rep}, difference GHS ${fmt(ac.difference)}`;
  }
  if (st === "none")         return `No match — reported ${rep}`;
  if (st === "not_provided") return "No amount given";
  return st || "—";
}

function triageSection(c) {
  return `
    <section style="margin-top:20px;">
      <h2 style="font-size:13px; text-transform:uppercase; letter-spacing:1px; color:#C9962B;
                 border-bottom:1px solid #ddd; padding-bottom:4px;">Triage — candidate transfers</h2>
      <table style="width:100%; border-collapse:collapse; font-size:12px;">
        <thead>
          <tr style="background:#f3f0e9;">
            <th style="text-align:left;padding:4px 6px;">TX</th>
            <th style="text-align:left;padding:4px 6px;">To</th>
            <th style="text-align:right;padding:4px 6px;">Amount (GHS)</th>
            <th style="text-align:left;padding:4px 6px;">Time</th>
            <th style="text-align:left;padding:4px 6px;">Channel</th>
          </tr>
        </thead>
        <tbody>
          ${(c.candidate_transfers || []).map(t => `
            <tr>
              <td style="padding:3px 6px;font-family:'JetBrains Mono',monospace;">${escape(t.tx_id)}</td>
              <td style="padding:3px 6px;">${escape(t.to_name)} <span style="color:#888;">${escape(t.to)}</span></td>
              <td style="padding:3px 6px;text-align:right;font-family:'JetBrains Mono',monospace;">${fmt(t.amount)}</td>
              <td style="padding:3px 6px;font-family:'JetBrains Mono',monospace;">${escape(t.timestamp.replace("T"," "))}</td>
              <td style="padding:3px 6px;">${escape(t.channel)}</td>
            </tr>`).join("")}
        </tbody>
      </table>
    </section>
  `;
}

function freezeSection(c) {
  const withFreeze = (c.nodes || []).filter(n => n.freeze);
  if (!withFreeze.length) {
    return `<p style="font-size:12px;color:#666;">No freeze activity recorded.</p>`;
  }
  return `
    <table style="width:100%; border-collapse:collapse; font-size:12px;">
      <thead>
        <tr style="background:#f3f0e9;">
          <th style="text-align:left;padding:4px 6px;">Account</th>
          <th style="text-align:left;padding:4px 6px;">Status</th>
          <th style="text-align:right;padding:4px 6px;">Amount</th>
          <th style="text-align:left;padding:4px 6px;">Requested by</th>
          <th style="text-align:left;padding:4px 6px;">Decided by</th>
          <th style="text-align:left;padding:4px 6px;">Reason</th>
        </tr>
      </thead>
      <tbody>
        ${withFreeze.map(n => `
          <tr>
            <td style="padding:3px 6px;font-family:'JetBrains Mono',monospace;">${escape(n.display_number || n.account_id)}</td>
            <td style="padding:3px 6px;">${escape(n.freeze_status)}</td>
            <td style="padding:3px 6px;text-align:right;font-family:'JetBrains Mono',monospace;">${fmt(n.freeze.hold_amount)}</td>
            <td style="padding:3px 6px;">
              ${escape(n.freeze.requested_by || "")}
              ${n.freeze.requested_at ? `<div style="color:#888;font-family:'JetBrains Mono',monospace;font-size:10px;">${escape(n.freeze.requested_at.replace("T"," "))}</div>` : ""}
            </td>
            <td style="padding:3px 6px;">
              ${escape(n.freeze.decided_by || "")}
              ${n.freeze.decided_at ? `<div style="color:#888;font-family:'JetBrains Mono',monospace;font-size:10px;">${escape(n.freeze.decided_at.replace("T"," "))}</div>` : ""}
            </td>
            <td style="padding:3px 6px;">${escape(n.freeze.reason || "")}</td>
          </tr>`).join("")}
      </tbody>
    </table>
  `;
}

function fmt(n) { return Number(n || 0).toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 }); }
function escape(s) { return String(s ?? "").replace(/[&<>"']/g, c => ({ "&":"&amp;","<":"&lt;",">":"&gt;","\"":"&quot;","'":"&#39;" }[c])); }
