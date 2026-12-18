/* Argus USSD phone simulator. No frameworks, no CDNs.
 *
 * Real handset behaviour:
 *   - Idle screen accepts digits, * and # typed on the keypad or on a
 *     physical keyboard. The typed string appears on the LCD.
 *   - Pressing the green Call key dials:
 *       *442#       -> main menu
 *       *442*1#     -> straight to Receipt flow
 *       *442*2#     -> straight to Report Fraud flow
 *     Anything else -> "Connection problem or invalid USSD code."
 *   - During a CON session, digits go into the reply buffer instead.
 *   - Backspace / C removes the last character; End / Esc drops the session.
 *
 * LCD modes:
 *   - .lcd with no modifier -> wallpaper style (idle dialling screen)
 *   - .lcd.paper            -> light paper style (CON/END states)
 * The `render()` function toggles this class based on the current state.
 */
(() => {
  "use strict";

  const body = document.body;
  const DEMO = body.dataset.demo === "1";

  // Subscribers come from a <script type="application/json" id="subscribersData">
  // tag so that a name containing an apostrophe cannot break HTML parsing.
  // Fall back to an empty list if the tag is missing.
  const SUBSCRIBERS = (() => {
    const el = document.getElementById("subscribersData");
    if (!el) return [];
    try {
      return JSON.parse(el.textContent || "[]");
    } catch (_e) {
      return [];
    }
  })();

  const SIM_TOKEN = document.querySelector('meta[name="x-sim-token"]').content;

  const SHORT_CODE = "*442#";
  const DIRECT_1 = "*442*1#";
  const DIRECT_2 = "*442*2#";
  const MIN_LOADING_MS = 600;
  const SESSION_TTL_MS = 90 * 1000;

  const $ = (id) => document.getElementById(id);

  const state = {
    mode: "idle",          // idle | loading | con | end
    dial: "",              // what's been typed on the idle screen
    sessionId: null,
    inputs: [],            // chain segments sent so far (no leading empty)
    prompt: "",
    softLeft: "Call",
    softRight: "Exit",
    inputBuffer: "",       // current reply being typed
    maskInput: false,
    deadline: null,
    tickTimer: null,
  };

  // -------------------------------------------------------------------------
  // status-bar clock
  // -------------------------------------------------------------------------
  function tickClock() {
    const el = $("lcdClock");
    if (el) el.textContent = new Date().toTimeString().slice(0, 5);
  }
  setInterval(tickClock, 15000);

  // -------------------------------------------------------------------------
  // SIM picker
  // -------------------------------------------------------------------------
  function renderSimPicker() {
    const sel = $("simPicker");
    if (!sel) return;
    sel.innerHTML = SUBSCRIBERS
      .map(s => `<option value="${escapeHtml(s.phone)}">${escapeHtml(s.name)} — ${escapeHtml(s.phone)}</option>`)
      .join("");

    sel.addEventListener("change", () => {
      const hint = $("pinHint");
      if (hint.hidden) return;
      hint.textContent = `Demo PIN for ${currentSimName()}: 1234`;
    });

    $("showPins").addEventListener("change", (e) => {
      const hint = $("pinHint");
      if (e.target.checked && DEMO) {
        hint.hidden = false;
        hint.textContent = "Demo PIN for all SIMs: 1234";
      } else {
        hint.hidden = true;
        hint.textContent = "";
      }
    });
  }

  function currentSimName() {
    const s = SUBSCRIBERS.find(x => x.phone === $("simPicker").value);
    return s ? s.name : "";
  }
  function currentSim() {
    return $("simPicker").value;
  }

  // -------------------------------------------------------------------------
  // LCD rendering
  // -------------------------------------------------------------------------
  function render() {
    // Toggle LCD mode: wallpaper idle vs paper CON/END.
    const lcdEl = $("lcd");
    if (lcdEl) lcdEl.classList.toggle("paper", state.mode !== "idle");

    const lcd = $("lcdBody");
    const softL = $("lcdLeftLabel");
    const softR = $("lcdRightLabel");
    const rockerL = $("rockerLeft");
    const rockerR = $("rockerRight");

    if (state.mode === "idle") {
      // Wallpaper style — big clock, dial string below.
      const now = new Date();
      const hh = now.getHours();
      const mm = String(now.getMinutes()).padStart(2, "0");
      const ampm = hh >= 12 ? "pm" : "am";
      const h12 = ((hh + 11) % 12) + 1;
      const dayNames = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"];
      const monthNames = ["Jan", "Feb", "Mar", "Apr", "May", "Jun",
                          "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
      const dateLine = `${dayNames[now.getDay()]} ${now.getDate()} ${monthNames[now.getMonth()]}`;

      lcd.innerHTML = `
        <div class="lcd-clock">${h12}:${mm}<small>${ampm}</small></div>
        <div class="lcd-date">${dateLine}</div>
        <div class="lcd-dial">${escapeHtml(state.dial)}</div>
        <div class="lcd-hint">Dial *442# then press Call</div>`;

      if (softL) softL.textContent = "Menu";
      if (softR) softR.textContent = "Contacts";
      if (rockerL) rockerL.textContent = "Menu";
      if (rockerR) rockerR.textContent = "Contacts";
      return;
    }

    if (state.mode === "loading") {
      lcd.innerHTML = `<div class="lcd-clock" style="font-size:18px;margin-top:40px;font-weight:600">USSD code running…</div>`;
      if (softL) softL.textContent = "Cancel";
      if (softR) softR.textContent = "";
      if (rockerL) rockerL.textContent = "";
      if (rockerR) rockerR.textContent = "";
      return;
    }

    const ttl = state.deadline
      ? Math.round((state.deadline - Date.now()) / 1000)
      : null;
    const countdown = (ttl !== null && ttl <= 15)
      ? `<div class="lcd-hint">Session expires in ${Math.max(0, ttl)}s</div>`
      : "";

    const shownInput = state.maskInput
      ? "*".repeat(state.inputBuffer.length)
      : state.inputBuffer;

    lcd.innerHTML = `
      <div class="lcd-body-text">${escapeHtml(state.prompt)}</div>
      <div class="lcd-input">${escapeHtml(shownInput)}<span class="lcd-caret">▌</span></div>
      ${countdown}`;

    if (softL) softL.textContent = state.softLeft;
    if (softR) softR.textContent = state.softRight;
    if (rockerL) rockerL.textContent = state.softLeft;
    if (rockerR) rockerR.textContent = state.softRight;
  }

  function escapeHtml(s) {
    return String(s ?? "").replace(/[&<>"']/g, c =>
      ({ "&":"&amp;","<":"&lt;",">":"&gt;","\"":"&quot;","'":"&#39;" }[c]));
  }

  // -------------------------------------------------------------------------
  // idle-screen dialing
  // -------------------------------------------------------------------------
  function appendDial(ch) {
    if (state.mode !== "idle") return;
    if (state.dial.length >= 24) return;
    state.dial += ch;
    render();
  }

  function backspaceDial() {
    if (state.mode !== "idle") return;
    state.dial = state.dial.slice(0, -1);
    render();
  }

  // -------------------------------------------------------------------------
  // call / softkey actions
  // -------------------------------------------------------------------------
  function pressCall() {
    if (state.mode === "idle") {
      const d = state.dial.trim();
      if (d === DIRECT_1 || d === DIRECT_2) {
        const seed = d === DIRECT_1 ? "1" : "2";
        startSession([seed]);
        return;
      }
      if (d !== SHORT_CODE) {
        setEnd("Connection problem or invalid USSD code.");
        return;
      }
      startSession([]);
      return;
    }
    if (state.mode === "con") {
      sendInput(state.inputBuffer);
    }
  }

  function pressSoftLeft() {
    if (state.mode === "idle") return pressCall();
    if (state.mode === "con") return sendInput(state.inputBuffer);
    if (state.mode === "end") return resetToIdle();
    if (state.mode === "loading") return cancelSession();
  }

  function pressSoftRight() {
    return cancelSession();
  }

  function pressEnd() {
    resetToIdle();
  }

  function resetToIdle() {
    state.mode = "idle";
    state.sessionId = null;
    state.inputs = [];
    state.prompt = "";
    state.inputBuffer = "";
    state.maskInput = false;
    state.deadline = null;
    state.dial = "";
    stopTick();
    render();
  }

  function cancelSession() {
    state.mode = "idle";
    state.sessionId = null;
    state.inputs = [];
    state.prompt = "";
    state.inputBuffer = "";
    state.maskInput = false;
    state.deadline = null;
    state.dial = "";
    stopTick();
    render();
  }

  // -------------------------------------------------------------------------
  // session lifecycle
  // -------------------------------------------------------------------------
  function startSession(seed) {
    state.sessionId = randomHex(16);
    state.inputs = seed.slice();
    state.mode = "loading";
    state.dial = "";
    render();

    const t0 = Date.now();
    sendToGateway()
      .then(r => {
        const elapsed = Date.now() - t0;
        const wait = Math.max(0, MIN_LOADING_MS - elapsed);
        setTimeout(() => applyResponse(r), wait);
      })
      .catch(() => setEnd("Network error. Try again."));
  }

  async function sendInput(value) {
    if (!state.sessionId) return;
    state.inputs.push(value);
    state.inputBuffer = "";
    state.mode = "loading";
    render();
    try {
      const r = await sendToGateway();
      applyResponse(r);
    } catch (e) {
      setEnd("Network error. Try again.");
    }
  }

  async function sendToGateway() {
    const text = state.inputs.join("*");
    const res = await fetch("/ussd-sim/gateway", {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        "X-Sim-Token": SIM_TOKEN,
      },
      credentials: "same-origin",
      body: JSON.stringify({
        sim_id: currentSim(),
        session_id: state.sessionId,
        service_code: SHORT_CODE,
        text,
      }),
    });
    if (!res.ok) throw new Error("gateway " + res.status);
    return res.json();
  }

  // -------------------------------------------------------------------------
  // response handling
  // -------------------------------------------------------------------------
  function applyResponse(r) {
    logInspector(r);
    if (r.type === "END") {
      setEnd(r.message);
      return;
    }
    state.mode = "con";
    state.prompt = r.message.replace(/^CON\s+/, "");
    state.maskInput = /pin/i.test(state.prompt);
    state.deadline = Date.now() + SESSION_TTL_MS;
    state.softLeft = "Reply";
    state.softRight = "Cancel";
    startTick();
    render();
  }

  function setEnd(message) {
    state.mode = "end";
    state.prompt = message.replace(/^END\s+/, "");
    state.inputBuffer = "";
    state.maskInput = false;
    state.softLeft = "OK";
    state.softRight = "Exit";
    stopTick();
    render();
    maybeShowLatestCase(message);
  }

  function startTick() {
    stopTick();
    state.tickTimer = setInterval(() => {
      if (state.mode !== "con") return stopTick();
      if (Date.now() >= state.deadline) {
        setEnd("Session expired. Dial *442# again.");
        return;
      }
      render();
    }, 1000);
  }

  function stopTick() {
    if (state.tickTimer) clearInterval(state.tickTimer);
    state.tickTimer = null;
  }

  function randomHex(n) {
    const a = new Uint8Array(n / 2);
    crypto.getRandomValues(a);
    return [...a].map(b => b.toString(16).padStart(2, "0")).join("");
  }

  // -------------------------------------------------------------------------
  // keypad wiring
  // -------------------------------------------------------------------------
  document.querySelectorAll("[data-digit]").forEach(btn => {
    btn.addEventListener("click", () => {
      const ch = btn.dataset.digit;
      if (state.mode === "idle") {
        appendDial(ch);
      } else if (state.mode === "con") {
        state.inputBuffer += ch;
        render();
      }
      btn.classList.add("pressed");
      setTimeout(() => btn.classList.remove("pressed"), 90);
    });
  });

  $("callKey").addEventListener("click", pressCall);
  $("endKey").addEventListener("click", pressEnd);
  $("softLeft").addEventListener("click", pressSoftLeft);
  $("softRight").addEventListener("click", pressSoftRight);

  // Big circular nav button behaves as OK/Enter.
  const navCircle = $("navCircle");
  if (navCircle) {
    navCircle.addEventListener("click", () => {
      if (state.mode === "idle") return pressCall();
      if (state.mode === "con") return sendInput(state.inputBuffer);
      if (state.mode === "end") return resetToIdle();
      if (state.mode === "loading") return cancelSession();
    });
  }

  $("clearKey").addEventListener("click", () => {
    if (state.mode === "idle") {
      backspaceDial();
    } else {
      state.inputBuffer = "";
      render();
    }
  });

  document.querySelectorAll("[data-nav]").forEach(btn => {
    btn.addEventListener("click", () => {
      const dir = btn.dataset.nav;
      if (dir === "up" || dir === "down") {
        $("lcdBody").scrollBy({ top: dir === "up" ? -40 : 40, behavior: "smooth" });
      } else if (dir === "ok") {
        if (state.mode === "idle") pressCall();
        else if (state.mode === "con") sendInput(state.inputBuffer);
        else if (state.mode === "end") resetToIdle();
      }
    });
  });

  // physical keyboard mirrors the on-screen keys exactly
  document.addEventListener("keydown", (e) => {
    if (e.target.matches("input,select,textarea")) return;

    if (/^[0-9*#]$/.test(e.key)) {
      if (state.mode === "idle") appendDial(e.key);
      else if (state.mode === "con") { state.inputBuffer += e.key; render(); }
      e.preventDefault();
    } else if (e.key === "Enter") {
      if (state.mode === "idle") pressCall();
      else if (state.mode === "con") sendInput(state.inputBuffer);
      else if (state.mode === "end") resetToIdle();
      e.preventDefault();
    } else if (e.key === "Backspace") {
      if (state.mode === "idle") backspaceDial();
      else { state.inputBuffer = state.inputBuffer.slice(0, -1); render(); }
      e.preventDefault();
    } else if (e.key === "Escape") {
      pressSoftRight();
      e.preventDefault();
    }
  });

  // -------------------------------------------------------------------------
  // inspector
  // -------------------------------------------------------------------------
  function logInspector(r) {
    const ol = $("inspectorLog");
    const li = document.createElement("li");
    const over = r.message.length > 182 ? " over" : "";
    const badge = r.type === "CON"
      ? '<span class="badge con">CON</span>'
      : '<span class="badge end">END</span>';
    li.innerHTML = `
      <span class="dir">${r.direction || "↔"}</span>
      <span>${escapeHtml(r.redacted_text || "")}</span>
      ${badge}
      <span class="lat">${r.latency_ms ?? "—"}ms</span>
      <span class="chars${over}">${r.message.length}ch</span>
    `;
    ol.prepend(li);
  }

  $("clearLog").addEventListener("click", () => {
    $("inspectorLog").innerHTML = "";
  });

  $("copyCurl").addEventListener("click", () => {
    // Redact any 4–6 digit segment in the chain before it lands on the
    // clipboard. Same rule the inspector uses: the PIN is masked as ****.
    // 13-digit account numbers and short menu choices pass through unchanged.
    const last = state.inputs.length
      ? state.inputs.map(p => (/^\d{4,6}$/.test(p) ? "****" : p)).join("*")
      : "";

    const cmd =
`curl -sS -X POST http://127.0.0.1:5000/ussd/callback \\
  -H 'X-Gateway-Key: $ARGUS_USSD_GATEWAY_KEY' \\
  -d 'sessionId=${state.sessionId || "deadbeef"}' \\
  -d 'serviceCode=*442#' \\
  -d 'phoneNumber=${currentSim()}' \\
  -d 'networkCode=gh' \\
  -d 'text=${last}'`;
    navigator.clipboard.writeText(cmd).then(
      () => toast("Copied to clipboard."),
      () => toast("Copy failed.")
    );
  });

  // -------------------------------------------------------------------------
  // scenario link
  // -------------------------------------------------------------------------
  function maybeShowLatestCase(message) {
    const m = /Ref:\s*(CASE-\d+)/.exec(message);
    if (!m) return;
    const box = $("latestCase");
    box.hidden = false;
    box.innerHTML = `Latest case: <strong>${m[1]}</strong> — ` +
      `<a href="/#war-room?case=${m[1]}">Open in Argus</a>`;
  }

  // -------------------------------------------------------------------------
  // toasts
  // -------------------------------------------------------------------------
  function toast(msg) {
    const host = $("toastHost");
    const el = document.createElement("div");
    el.className = "toast";
    el.textContent = msg;
    host.appendChild(el);
    setTimeout(() => el.remove(), 3500);
  }

  // -------------------------------------------------------------------------
  // boot
  // -------------------------------------------------------------------------
  renderSimPicker();
  tickClock();
  render();

})();
