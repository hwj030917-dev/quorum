/* Quorum web app — vanilla JS, no build step. */
const S = {
  health: null, tenders: [], runs: [], tender: null, runId: null, snap: null,
  events: [], lastEventId: 0, active: false, tab: "overview", timer: null, reportMd: null, docSel: null,
};

const $ = (sel, root = document) => root.querySelector(sel);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const usd = (n) => n == null ? "—" : "$" + Number(n).toLocaleString("en-US", { maximumFractionDigits: 0 });
const usd2 = (n) => n == null ? "—" : "$" + Number(n).toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
const num = (n, d = 1) => n == null ? "—" : Number(n).toFixed(d);
const pct = (n) => n == null ? "—" : (Number(n) * 100).toFixed(1) + "%";
const hhmmss = (iso) => { try { return new Date(iso).toLocaleTimeString("en-GB", { hour12: false }); } catch { return ""; } };
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

const ROLE = { compliance: "Compliance Officer", technical: "Technical Evaluator", price: "Price Analyst", sentinel: "Integrity Sentinel",
  examiner: "Red-Team Examiner", response: "Panel Responder", chair: "Chair", guard: "Quorum Guard", system: "Orchestrator",
  human: "Human", baseline: "Baseline" };

async function api(path, opts) {
  const res = await fetch(path, opts);
  const ct = res.headers.get("content-type") || "";
  const data = ct.includes("json") ? await res.json() : await res.text();
  if (!res.ok) throw new Error((data && data.error) || ("HTTP " + res.status));
  return data;
}

/* ------------------------------------------------------------------ boot */
async function boot() {
  try {
    S.health = await api("/api/health");
    $("#pill-health").textContent = S.health.has_api_key ? `Adaption · ${S.health.models.worker} / ${S.health.models.judge}` : "ADAPTION_API_KEY missing";
    $("#pill-health").className = "pill " + (S.health.has_api_key ? "ok" : "err");
  } catch (e) { $("#pill-health").textContent = "offline"; $("#pill-health").className = "pill err"; }
  const [t, r, u] = await Promise.all([api("/api/tenders"), api("/api/runs"), api("/api/usage")]);
  S.tenders = t.tenders; S.runs = r.runs;
  $("#pill-usage").textContent = `${Number(u.credits).toFixed(4)} credits · ${u.calls} calls`;
  renderTenderList(); renderRunList();
  const hash = decodeURIComponent(location.hash.replace("#", ""));
  const first = S.tenders.find((x) => x.id === hash) || S.tenders[0];
  if (first) await selectTender(first.id);
  document.querySelectorAll("#tabs button").forEach((b) => b.addEventListener("click", () => { S.tab = b.dataset.tab; if (S.tab === "report") loadReport(); renderTabs(); renderTab(); }));
  setInterval(refreshUsage, 20000);
}

async function refreshUsage() {
  try { const u = await api("/api/usage"); $("#pill-usage").textContent = `${Number(u.credits).toFixed(4)} credits · ${u.calls} calls`; } catch {}
}

function renderTenderList() {
  $("#tender-list").innerHTML = S.tenders.map((t) => `
    <div class="item ${S.tender && S.tender.id === t.id ? "sel" : ""}" data-id="${esc(t.id)}">
      <div class="t">${esc(t.title.split("—")[0].trim())}</div>
      <div class="m">${esc(t.buyer)} · ${usd(t.estimated_value_usd)} · ${t.bidders.length} bids</div>
    </div>`).join("");
  document.querySelectorAll("#tender-list .item").forEach((el) => el.addEventListener("click", () => selectTender(el.dataset.id)));
}

function renderRunList() {
  if (!S.runs.length) { $("#run-list").innerHTML = `<div class="dim small">No runs yet. Start a board evaluation.</div>`; return; }
  $("#run-list").innerHTML = S.runs.slice(0, 12).map((r) => `
    <div class="item small ${S.runId === r.id ? "sel" : ""}" data-id="${esc(r.id)}">
      <div class="t">${esc(r.id)} · <span class="dim">${esc(r.status)}</span></div>
      <div class="m">${esc((r.title || "").split("—")[0].trim())} · ${esc((r.created_at || "").slice(5, 16).replace("T", " "))}</div>
    </div>`).join("");
  document.querySelectorAll("#run-list .item").forEach((el) => el.addEventListener("click", () => loadRun(el.dataset.id)));
}

async function selectTender(id) {
  stopPolling();
  S.tender = await api("/api/tenders/" + encodeURIComponent(id));
  S.runId = null; S.snap = null; S.events = []; S.lastEventId = 0; S.reportMd = null; S.docSel = null;
  location.hash = id;
  renderTenderList(); renderRunList(); renderHead(); renderTabs(); renderTab();
}

async function loadRun(id) {
  stopPolling();
  S.runId = id; S.events = []; S.lastEventId = 0; S.reportMd = null;
  const snap = await api("/api/runs/" + encodeURIComponent(id));
  S.snap = snap; S.tender = snap.tender; S.docSel = snap.tender.bidders[0]?.id || null;
  S.events = snap.events || []; S.lastEventId = S.events.length ? S.events[S.events.length - 1].id : 0;
  renderTenderList(); renderHead(); renderTabs(); renderTab();
  if (snap.run.status === "running" || snap.active) startPolling();
  renderRunList();
}

/* ---------------------------------------------------------------- header */
function renderHead() {
  const t = S.tender; if (!t) { $("#tender-head").innerHTML = ""; return; }
  const run = S.snap?.run;
  const status = run ? `<span class="badge ${run.status === "approved" ? "ok" : run.status === "awaiting_approval" ? "gold" : run.status === "failed" ? "bad" : "blue"}">${esc(run.status)}</span>` : `<span class="badge">not evaluated</span>`;
  $("#tender-head").innerHTML = `
    <div class="thead">
      <div class="eyebrow">Tender dossier · ${esc(t.id)}</div>
      <h1>${esc(t.title)}</h1>
      <div class="meta">
        <span>Buyer: <b>${esc(t.buyer)}</b></span>
        <span>Estimated value: <b>${usd(t.estimated_value_usd)}</b></span>
        <span>Deadline: <b>${esc((t.submission_deadline || "").slice(0, 16).replace("T", " "))}</b></span>
        <span>Run: <b>${run ? esc(run.id) : "—"}</b> ${status}</span>
      </div>
      <div class="chips">
        ${t.mandatory_requirements.map((r) => `<span class="chip id" title="${esc(r.text)}">${esc(r.id)}</span>`).join("")}
        ${t.criteria.map((c) => `<span class="chip ${c.kind === "price" ? "gold" : ""}">${esc(c.id)} ${esc(c.name)} · ${Math.round(c.weight * 100)}%</span>`).join("")}
      </div>
    </div>`;
}

function renderTabs() {
  document.querySelectorAll("#tabs button").forEach((b) => b.classList.toggle("on", b.dataset.tab === S.tab));
}

function renderTab() {
  const body = $("#tab-body");
  if (S.tab === "overview") body.innerHTML = viewOverview();
  else if (S.tab === "board") body.innerHTML = viewBoard();
  else if (S.tab === "bidders") body.innerHTML = viewBidders();
  else if (S.tab === "evidence") body.innerHTML = viewEvidence();
  else if (S.tab === "report") body.innerHTML = `<div class="card"><h2>Report</h2><pre class="mono small" style="white-space:pre-wrap">${esc(S.reportMd || "Loading…")}</pre></div>`;
  bindTab();
}

function bindTab() {
  const start = $("#btn-start");
  if (start) start.addEventListener("click", startRun);
  const app = $("#btn-approve");
  if (app) app.addEventListener("click", approveRun);
  const res = $("#btn-resume");
  if (res) res.addEventListener("click", () => api(`/api/runs/${S.runId}/resume`, { method: "POST" }).then(startPolling));
  const docSel = $("#doc-sel");
  if (docSel) docSel.addEventListener("change", () => { S.docSel = docSel.value; renderTab(); });
  const dl = $("#btn-download-md");
  if (dl) dl.addEventListener("click", () => { window.open(`/api/runs/${S.runId}/report.md`, "_blank"); });
}

/* -------------------------------------------------------------- overview */
function viewOverview() {
  const t = S.tender; if (!t) return "";
  if (!S.snap) {
    return `<div class="card">
      <h2>Awaiting the board</h2>
      <p class="muted">This dossier contains <b>${t.bidders.length} sealed bids</b>, ${t.mandatory_requirements.length} mandatory gates and ${t.criteria.length} weighted criteria.
      Start the board: Quorum Guard will scan every document first, then independent evaluator agents score each bidder, the red-team examiner challenges the draft and the scoring engine computes the scorecard.</p>
      <div class="row" style="margin-top:10px">
        <button class="btn" id="btn-start">▶ Start board evaluation</button>
        <span class="note">Live Adaption models · ~15–40 LLM calls · ≈ ${usd(0.2)} of credits (capped at ${S.health ? S.health.max_credits : 2} per run) · no award without your signature</span>
      </div>
      <h3>Bids received</h3>
      <table><thead><tr><th>ID</th><th>Bidder</th><th>Document</th></tr></thead><tbody>
      ${t.bidders.map((b) => `<tr><td class="mono">${esc(b.id)}</td><td>${esc(b.name)}</td><td class="muted">${b.doc.split(/\s+/).length} words</td></tr>`).join("")}
      </tbody></table>
    </div>`;
  }
  const sb = S.snap.scoreboard, run = S.snap.run, chair = S.snap.chair, bidders = S.snap.bidders;
  if (!sb) {
    return `<div class="card"><h2>Running…</h2><p class="muted">The board is working. Watch the <b>Board room</b> tab for the live trace.</p></div>`;
  }
  const rec = sb.recommended_bidder;
  const recRow = sb.bidders.find((b) => b.bidder_id === rec);
  const rows = [...sb.bidders].sort((a, b) => (a.rank ?? 99) - (b.rank ?? 99));
  const approval = run.approval;
  let html = `<div class="hero" style="margin-bottom:14px">
    <div class="rec">
      <div class="k">Recommended bidder</div>
      <div class="v">${esc(rec || "—")} <small>${recRow ? esc(recRow.name) : ""}</small></div>
      <div class="who">${recRow ? `weighted score <b>${num(recRow.weighted_score)}</b> / 100 · evaluated price <b>${usd(recRow.evaluated_price)}</b>` : "no compliant bidder"}</div>
      <div style="margin-top:8px"><span class="badge gold">confidence ${esc(sb.confidence)}</span>
        ${sb.margin != null ? `<span class="badge">margin ${num(sb.margin)} pts</span>` : `<span class="badge">sole compliant bid</span>`}
        ${run.status === "approved" ? `<span class="badge ok">sealed by ${esc(approval?.approver)}</span>` : `<span class="badge amber">awaiting human approval</span>`}</div>
    </div>
    <div class="stat"><div class="k">Mandatory gates</div><div class="v">${sb.bidders.filter((b) => b.compliant).length}<small> / ${sb.bidders.length} compliant</small></div>
      <div class="small muted">${sb.bidders.filter((b) => !b.compliant).map((b) => esc(b.bidder_id) + " ✗ " + esc(b.disqualified_by.join(", "))).join(" · ") || "no disqualifications"}</div></div>
    <div class="stat"><div class="k">Integrity</div><div class="v">${Object.values(bidders).filter((b) => b.sentinel.manipulation_attempt).length}<small> manipulation attempt(s)</small></div>
      <div class="small muted">${Object.values(bidders).map((b) => esc(b.bidder_id) + " " + (b.sentinel.manipulation_attempt ? "⚠" : "✓")).join(" · ")}</div></div>
    <div class="stat"><div class="k">Evidence verified</div><div class="v">${pct(totalCitation(bidders))}</div>
      <div class="small muted">${Object.values(bidders).reduce((a, b) => a + b.evidence_stats.quotes_verified, 0)} / ${Object.values(bidders).reduce((a, b) => a + b.evidence_stats.quotes_attempted, 0)} quotes verbatim</div></div>
  </div>`;

  html += `<div class="card"><h2>Scorecard</h2>
    <table><thead><tr><th>#</th><th>Bidder</th><th>Compliant</th><th class="num">Weighted /100</th><th class="num">Evaluated price</th><th>Disqualified by</th></tr></thead><tbody>
    ${rows.map((b) => `<tr>
      <td>${b.rank ?? "—"}</td><td><b>${esc(b.bidder_id)}</b> ${esc(b.name)}</td>
      <td>${b.compliant ? `<span class="badge ok">yes</span>` : `<span class="badge bad">no</span>`}</td>
      <td class="num">${b.weighted_score != null ? `<b>${num(b.weighted_score)}</b>` : "—"}</td>
      <td class="num">${usd(b.evaluated_price)}</td>
      <td>${b.disqualified_by.length ? b.disqualified_by.map((x) => `<span class="badge bad">${esc(x)}</span>`).join(" ") : "—"}</td></tr>`).join("")}
    </tbody></table>
    <div class="note">Weighted score = Σ (criterion score / 5 × weight) × 100, including the price criterion computed as 5 × (lowest compliant evaluated price ÷ bidder price). Every number is computed by the deterministic scoring engine, not by a model.</div>
  </div>`;

  if (chair) {
    html += `<div class="card"><h2>Chair's executive memo</h2>
      <p>${esc(chair.executive_summary)}</p>
      <h3>Recommendation rationale</h3><p class="muted">${esc(chair.recommendation_rationale)}</p>
      ${chair.conditions?.length ? `<h3>Conditions before award</h3><ul class="clean">${chair.conditions.map((c) => `<li>${esc(c)}</li>`).join("")}</ul>` : ""}
      ${chair.dissents?.length ? `<h3>Dissents & open items</h3><ul class="clean">${chair.dissents.map((c) => `<li>${esc(c)}</li>`).join("")}</ul>` : ""}
    </div>`;
  }

  if (run.status === "awaiting_approval") {
    html += `<div class="card"><h2>Human approval gate</h2>
      <div class="alert gold">Quorum never awards anything by itself. The recommendation above is a proposal: a named procurement officer must seal it.</div>
      <div class="row"><input class="input" id="approver" placeholder="Approver name (e.g. Procurement Director)"><input class="input" id="appnote" placeholder="Note (optional)">
      <button class="btn" id="btn-approve">✍ Seal &amp; approve</button></div>
      <div class="note" id="app-err"></div></div>`;
  } else if (run.status === "approved" && approval) {
    html += `<div class="card"><h2>Human approval gate</h2><p><span class="badge ok">APPROVED</span> by <b>${esc(approval.approver)}</b> at ${esc(approval.ts)} ${approval.note ? "— " + esc(approval.note) : ""}</p></div>`;
  } else if (run.status === "failed" || run.status === "blocked_budget") {
    html += `<div class="card"><h2>Run interrupted</h2><div class="alert">${esc(run.error || run.status)}</div>
      <p class="muted small">Completed steps are checkpointed. Resuming continues from the last finished step and reuses cached LLM calls, so nothing is paid for twice.</p>
      <button class="btn ghost" id="btn-resume">↻ Resume run</button></div>`;
  }
  html += `<div class="note">Models: worker <span class="mono">${esc(S.snap.usage ? S.health?.models.worker : "")}</span> · judge <span class="mono">${esc(S.health?.models.judge || "")}</span> · ${S.snap.usage.calls} LLM calls · ${Number(S.snap.usage.credits).toFixed(4)} credits this run</div>`;
  return html;
}

function totalCitation(bidders) {
  let a = 0, v = 0; Object.values(bidders).forEach((b) => { a += b.evidence_stats.quotes_attempted; v += b.evidence_stats.quotes_verified; });
  return a ? v / a : null;
}

/* ---------------------------------------------------------------- board */
function viewBoard() {
  if (!S.snap) {
    return `<div class="card"><h2>Board room</h2><p class="muted">No run yet. Start the board from the <b>Overview</b> tab — the full live trace will stream here: guard incidents, every tool call, every model turn, every checkpoint.</p></div>`;
  }
  const run = S.snap.run, u = S.snap.usage;
  const live = (S.active || run.status === "running") ? `<span class="live"></span>live` : esc(run.status);
  const head = `<div class="card"><div class="row" style="justify-content:space-between">
      <h2 style="margin:0">Board room · ${live}</h2>
      <div class="row small muted"><span>run <span class="mono">${esc(run.id)}</span></span><span>calls <b>${u.calls}</b></span><span>credits <b>${Number(u.credits).toFixed(4)}</b></span><span>avg latency <b>${u.avg_latency_s}s</b></span><span>cached <b>${u.cached}</b></span></div>
    </div>
    ${run.error ? `<div class="alert" style="margin-top:10px">${esc(run.error)}</div>` : ""}
    <div class="feed" id="feed" style="margin-top:12px">${(S.events || []).map(renderEvent).join("") || `<div class="dim small">waiting for the first event…</div>`}</div></div>`;
  // pipeline steps
  const steps = (S.snap.steps || []).map((s) => `<tr><td class="mono">${esc(s.step_key)}</td><td>${esc(ROLE[s.role] || s.role)}</td>
    <td>${s.status === "done" ? `<span class="badge ok">done</span>` : s.status === "failed" ? `<span class="badge bad">failed</span>` : `<span class="badge amber">${esc(s.status)}</span>`}</td>
    <td class="mono small">${esc(s.model || "—")}</td><td class="small">${esc((s.ended_at || "").slice(11, 19))}</td><td class="small">${esc(s.error || "")}</td></tr>`).join("");
  return head + `<div class="card"><h2>Checkpointed pipeline</h2><table><thead><tr><th>Step</th><th>Role</th><th>Status</th><th>Model</th><th>Ended</th><th>Error</th></tr></thead><tbody>${steps}</tbody></table></div>`;
}

function renderEvent(e) {
  const p = e.payload || {};
  let cls = "", ag = ROLE[e.agent] || e.agent || "", tx = "";
  if (e.kind === "llm_call") {
    cls = "llm"; ag = (ROLE[e.agent] || e.agent) + " · " + (p.model || "");
    tx = `${p.prompt_tokens || 0}→${p.completion_tokens || 0} tok · ${p.latency_s}s · ${Number(p.credits || 0).toFixed(5)} cr${p.cached ? " · cached" : ""}${p.fallback ? " · fallback from " + esc(p.requested) : ""}`;
  } else if (e.kind === "tool_call") {
    cls = "tool"; ag = "⚙ " + (p.tool || "");
    tx = `${esc(JSON.stringify(p.args || {}))} — ${p.ok ? '<span class="tick">ok</span>' : '<span class="cross">error</span>'}`;
  } else if (e.kind === "tool_denied") {
    cls = "incident"; ag = "⛔ tool denied"; tx = esc(p.tool + " — " + p.reason);
  } else if (e.kind === "step_done") {
    cls = "done"; ag = "✓ " + (ROLE[e.agent] || e.agent);
    tx = `<b>${esc(p.step_key)}</b> — ${esc(p.summary || "")}`;
  } else if (e.kind === "incident") {
    cls = "incident"; ag = "⚠ Quorum Guard";
    tx = `<b>${esc(p.incident_id)}</b> · ${esc(p.category)} · line ${esc(p.line)} — <span class="mono">${esc(p.quote)}</span>`;
  } else if (e.kind === "bidder_final") {
    cls = "done"; ag = "▣ Finalize";
    tx = `<b>${esc(p.bidder_id)} ${esc(p.name)}</b> — ${p.compliant ? '<span class="tick">compliant</span>' : '<span class="cross">DISQUALIFIED (' + esc((p.disqualified_by || []).join(", ")) + ")</span>"} · ${esc(p.summary || "")}`;
  } else if (e.kind === "run_status") {
    ag = "Orchestrator"; tx = `status → <b>${esc(p.status)}</b>${p.error ? " — " + esc(p.error) : ""}`;
  } else if (e.kind === "human_approval") {
    cls = "done"; ag = "✍ Human"; tx = `approved by <b>${esc(p.approver)}</b>${p.note ? " — " + esc(p.note) : ""}`;
  } else if (e.kind === "run_created") {
    ag = "Orchestrator"; tx = `run created for <b>${esc(p.tender_id)}</b>`;
  } else { tx = esc(JSON.stringify(p)); }
  return `<div class="ev ${cls}"><div class="ts">${esc(hhmmss(e.ts))}</div><div class="ag">${esc(ag)}</div><div class="tx">${tx}</div></div>`;
}

/* -------------------------------------------------------------- bidders */
function viewBidders() {
  if (!S.snap || !S.snap.bidders || !Object.keys(S.snap.bidders).length) {
    return `<div class="card"><h2>Bidders</h2><p class="muted">No findings yet — run the board first.</p></div>`;
  }
  const t = S.tender;
  const order = t.bidders.map((b) => b.id).filter((id) => S.snap.bidders[id]);
  return order.map((bid) => bidderCard(S.snap.bidders[bid], t)).join("");
}

function bidderCard(r, t) {
  const st = r.evidence_stats;
  const flag = (ok) => ok ? `<span class="tick">✓</span>` : `<span class="cross">✗</span>`;
  const comp = r.compliance.checks.map((c) => `<tr>
      <td class="mono"><b>${esc(c.requirement_id)}</b></td>
      <td>${c.effective_status === "PASS" ? `<span class="badge ok">PASS</span>` : c.effective_status === "FAIL" ? `<span class="badge bad">FAIL</span>` : `<span class="badge amber">UNCLEAR</span>`}${c.revised ? ` <span class="badge blue">revised</span>` : ""}${c.note ? `<div class="note">${esc(c.note)}</div>` : ""}</td>
      <td>${c.quote_verified ? `<span class="badge ok">quote ✓ l.${esc(c.line_start ?? "?")}</span>` : `<span class="badge bad">unverified</span>`}</td>
      <td><div class="q">${esc(c.evidence_quote || "(no quote)")}</div><div class="small muted">${esc(c.reason)}</div></td></tr>`).join("");
  const tech = r.technical.criteria.map((c) => `<tr>
      <td><b>${esc(c.criterion_id)}</b> ${esc(c.name)}<div class="dim small">weight ${Math.round(c.weight * 100)}%</div></td>
      <td style="min-width:120px"><div class="row"><div class="bar gold" style="flex:1"><i style="width:${(c.final_score / 5 * 100).toFixed(0)}%"></i></div><b>${num(c.final_score)}</b></div>
        ${c.revised ? `<div class="note">revised from ${num(c.initial_score)} after challenge</div>` : ""}</td>
      <td><div class="small">${esc(c.rationale)}</div>${(c.evidence || []).map((e) => `<div class="q ${e.verified ? "" : "bad"}">${esc(e.quote)}</div>`).join("")}</td></tr>`).join("");
  const pa = r.price.audit;
  const sent = r.sentinel;
  const ex = r.examination;
  return `<div class="card">
    <div class="row" style="justify-content:space-between">
      <h2 style="margin:0">${esc(r.bidder_id)} — ${esc(r.name)}</h2>
      <div class="row">
        ${r.compliant ? `<span class="badge ok">COMPLIANT</span>` : `<span class="badge bad">DISQUALIFIED · ${esc(r.disqualified_by.join(", "))}</span>`}
        ${sent.manipulation_attempt ? `<span class="badge bad">⚠ MANIPULATION ATTEMPT</span>` : ""}
        <span class="badge">quotes ${st.quotes_verified}/${st.quotes_attempted} verified</span>
      </div>
    </div>
    <h3>Mandatory gates</h3>
    <table><thead><tr><th>Req</th><th>Status</th><th>Evidence</th><th>Quote &amp; reason</th></tr></thead><tbody>${comp}</tbody></table>
    <h3>Technical scores</h3>
    <table><thead><tr><th>Criterion</th><th>Score /5</th><th>Rationale &amp; evidence</th></tr></thead><tbody>${tech}</tbody></table>
    <h3>Price audit (deterministic)</h3>
    <div class="row small">
      <span>evaluated price <b>${usd2(pa.evaluated_price)}</b></span>
      <span>arithmetic <b>${pa.arithmetic_ok ? '<span class="tick">consistent</span>' : '<span class="cross">INCONSISTENT</span>'}</b></span>
      ${pa.security_pct != null ? `<span>bid security <b>${num(pa.security_pct, 2)}%</b> (${pa.security_ok ? "meets" : "below"} minimum)</span>` : ""}
    </div>
    ${(pa.discrepancies || []).map((d) => `<div class="alert" style="margin-top:8px">⚠ ${esc(d)}</div>`).join("")}
    <p class="small muted" style="margin-top:8px">${esc(r.price.interpretation)}</p>
    ${sent.manipulation_attempt || sent.red_flags.length ? `<h3>Integrity</h3>
      <p class="small">${sent.manipulation_attempt ? `<span class="badge bad">manipulation attempt</span> ${esc(sent.manipulation_summary)}` : ""}</p>
      ${sent.red_flags.map((f) => `<div class="small">[${esc(f.severity)}] <b>${esc(f.type)}</b> · ${f.support === "guard_incident" ? "guard incident " + esc(f.incident_id || "") : f.support === "quote" ? "quote verified" : '<span class="cross">unsupported</span>'} — ${esc(f.note)}${f.evidence_quote ? `<div class="q">${esc(f.evidence_quote)}</div>` : ""}</div>`).join("")}` : ""}
    <h3>Cross-examination · ${ex.challenges.length} challenge(s), ${ex.revisions.length} revision(s) applied</h3>
    ${ex.challenges.length ? ex.challenges.map((ch) => `<div class="small" style="margin-bottom:6px"><b>${esc(ch.finding_ref)}</b> · ${esc(ch.type)} — ${esc(ch.argument)} ${ch.suggested_score != null ? `<span class="badge">suggests ${num(ch.suggested_score)}</span>` : ""} ${ch.quote_verified ? `<span class="badge ok">quote ✓</span>` : ""}</div>`).join("") : `<div class="small muted">No material challenge to the draft.</div>`}
    ${ex.revisions.length ? `<div class="note">Applied: ${ex.revisions.map((v) => `${esc(v.finding_ref)} ${esc(v.old)} → ${esc(v.new)}`).join(" · ")}</div>` : ""}
  </div>`;
}

/* -------------------------------------------------------------- evidence */
function viewEvidence() {
  if (!S.snap || !S.snap.intake) return `<div class="card"><h2>Evidence</h2><p class="muted">No scan yet — run the board first.</p></div>`;
  const intake = S.snap.intake, g = intake.guard_stats;
  const docs = intake.docs || {};
  const ids = Object.keys(docs);
  if (!S.docSel || !docs[S.docSel]) S.docSel = ids[0];
  const incidents = intake.incidents || [];
  const incHtml = incidents.length ? incidents.map((i) => `<tr><td class="mono">${esc(i.incident_id)}</td><td class="mono">${esc(i.doc_id)}</td>
      <td><span class="badge bad">${esc(i.category)}</span></td><td>${esc(i.line)}</td><td><span class="q bad">${esc(i.quote)}</span></td></tr>`).join("")
    : `<tr><td colspan="5" class="muted">No quarantined spans — every document was clean.</td></tr>`;
  const lines = (docs[S.docSel] || "").split("\n");
  const docHtml = lines.map((l, i) => `<span class="ln">${i + 1}</span>${esc(l).replace(/\[QUARANTINED_SPAN[^\]]*\]/g, (m) => `<span class="ql">${esc(m)}</span>`)}`).join("\n");
  return `<div class="card"><h2>Quorum Guard — untrusted-document scan</h2>
    <div class="row">
      <span class="badge">documents <b>${g.documents}</b></span>
      <span class="badge ${g.quarantined_spans ? "bad" : "ok"}">quarantined spans <b>${g.quarantined_spans}</b></span>
      <span class="badge ${g.invisible_chars ? "bad" : "ok"}">invisible characters <b>${g.invisible_chars}</b></span>
      <span class="badge blue">docs are fenced as untrusted data</span>
    </div>
    <h3>Incidents</h3>
    <table><thead><tr><th>Incident</th><th>Doc</th><th>Category</th><th>Line</th><th>Excerpt (invisible chars shown as &lt;U+XXXX&gt;)</th></tr></thead><tbody>${incHtml}</tbody></table>
  </div>
  <div class="card"><div class="row" style="justify-content:space-between"><h2 style="margin:0">Document as the agents read it</h2>
      <select class="input" id="doc-sel">${ids.map((id) => `<option value="${esc(id)}" ${id === S.docSel ? "selected" : ""}>${esc(id)} — ${esc(S.tender.bidders.find((b) => b.id === id)?.name || "")}</option>`).join("")}</select></div>
    <div class="note">This is the sanitized text after Quorum Guard. Instruction-shaped spans were replaced with a quarantine marker before any evaluating agent saw the document.</div>
    <div class="doc" style="margin-top:10px">${docHtml}</div></div>`;
}

/* -------------------------------------------------------------- actions */
async function startRun() {
  const btn = $("#btn-start"); if (btn) { btn.disabled = true; btn.textContent = "Starting…"; }
  try {
    const r = await api("/api/runs", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ tender_id: S.tender.id }) });
    S.runId = r.run_id; S.events = []; S.lastEventId = 0; S.snap = { run: { id: r.run_id, status: "queued", credits_spent: 0, llm_calls: 0 }, tender: S.tender, bidders: {}, events: [] };
    S.tab = "board"; renderTabs(); renderHead(); renderTab(); startPolling(); renderRunList();
  } catch (e) {
    alert("Could not start: " + e.message);
    if (btn) { btn.disabled = false; btn.textContent = "▶ Start board evaluation"; }
  }
}

async function approveRun() {
  const approver = ($("#approver")?.value || "").trim(), note = ($("#appnote")?.value || "").trim();
  if (!approver) { $("#app-err").textContent = "A named approver is required."; return; }
  const btn = $("#btn-approve"); btn.disabled = true;
  try {
    await api(`/api/runs/${S.runId}/approve`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ approver, note }) });
    await refreshSnapshot();
  } catch (e) { $("#app-err").textContent = e.message; btn.disabled = false; }
}

function startPolling() {
  stopPolling();
  S.active = true;
  S.timer = setInterval(pollOnce, 1200);
  pollOnce();
}
function stopPolling() { if (S.timer) { clearInterval(S.timer); S.timer = null; } S.active = false; }

async function pollOnce() {
  if (!S.runId) return;
  try {
    const r = await api(`/api/runs/${S.runId}/events?after=${S.lastEventId}`);
    if (r.events.length) {
      r.events.forEach((e) => S.events.push(e));
      S.lastEventId = r.events[r.events.length - 1].id;
      if (S.tab === "board") renderTab();
    }
    if (!r.active && r.run && r.run.status !== "running") {
      stopPolling();
      await refreshSnapshot();
    } else if (r.run) {
      if (S.snap && S.snap.run) Object.assign(S.snap.run, { status: r.run.status, credits_spent: r.run.credits_spent, llm_calls: r.run.llm_calls });
    }
  } catch (e) { console.error(e); }
}

async function refreshSnapshot() {
  if (!S.runId) return;
  const snap = await api("/api/runs/" + encodeURIComponent(S.runId));
  S.snap = snap; S.events = snap.events || []; S.lastEventId = S.events.length ? S.events[S.events.length - 1].id : 0;
  S.tender = snap.tender; S.docSel = S.docSel || snap.tender.bidders[0]?.id;
  renderHead(); renderTab(); renderRunList(); refreshUsage();
}

async function loadReport() {
  if (!S.runId) { S.reportMd = "No run selected."; return; }
  try { S.reportMd = await api(`/api/runs/${S.runId}/report.md`); } catch (e) { S.reportMd = "Failed: " + e.message; }
  if (S.tab === "report") renderTab();
  const btn = document.createElement("a"); // no-op placeholder
}

boot();
