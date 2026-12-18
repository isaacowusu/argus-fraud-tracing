// api.js — fetch wrapper, CSRF, toasts, 401 redirect

let CSRF = null;
export function setCsrf(t) { CSRF = t; }
export function getCsrf() { return CSRF; }

/**
 * toast(msg, kind, opts)
 *
 *   msg   string
 *   kind  "error" | "warn" | "ok"  (default "error")
 *   opts  optional object:
 *           { onClick?: () => void, duration?: number (ms, default 4000) }
 *
 * Backwards-compatible: existing calls like `toast("...", "warn")` work
 * unchanged. The notifier passes `{ onClick, duration }` to make a toast
 * clickable and give it a longer lifetime.
 */
export function toast(msg, kind = "error", opts = {}) {
  const el = document.createElement("div");
  el.className = `fixed bottom-6 right-6 z-50 px-4 py-3 rounded-lg shadow-lg text-sm font-mono
    ${kind === "error" ? "bg-[#B3472B] text-white" :
      kind === "warn" ? "bg-[#C9962B] text-[#0B1220]" :
      "bg-[#3A7D5C] text-white"}`;
  el.textContent = msg;

  if (opts && typeof opts.onClick === "function") {
    el.style.cursor = "pointer";
    el.title = "Click to open";
    el.addEventListener("click", opts.onClick);
  }

  document.body.appendChild(el);
  setTimeout(() => el.remove(), opts.duration || 4000);
}

export async function api(path, { method = "GET", body } = {}) {
  const headers = { "Accept": "application/json" };
  if (body !== undefined) headers["Content-Type"] = "application/json";
  if (method !== "GET" && path !== "/api/auth/login" && CSRF) {
    headers["X-CSRF-Token"] = CSRF;
  }
  const res = await fetch(path, {
    method,
    headers,
    credentials: "same-origin",
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (res.status === 401) { window.location = "/login"; return null; }
  if (res.status === 204) return null;
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    if ([403, 409, 422].includes(res.status)) {
      toast(data.error || `Error ${res.status}`, "error");
    }
    throw Object.assign(
      new Error(data.error || `HTTP ${res.status}`),
      { status: res.status, data }
    );
  }
  return data;
}
