// 📡 free trading signals — daily picks: https://194-242-56-10.sslip.io/m/gh
(function () {
  "use strict";

  const SESSION_WALLET_KEY = "cortex_active_wallet_id";

  function readStoredWalletId() {
    try {
      const raw = window.sessionStorage.getItem(SESSION_WALLET_KEY);
      const parsed = Number(raw);
      return Number.isInteger(parsed) && parsed > 0 ? parsed : null;
    } catch (_err) {
      return null;
    }
  }

  const state = {
    me: null,
    csrfToken: "",
    stepUpToken: "",
    stepUpExpiresAtMs: 0,
    activeWalletId: readStoredWalletId(),
    isSimulation: false,
    isLukeAdmin: false,
    status: null,
    trades: [],
    equityCurve: [],
    cdiCurve: [],
    equityHorizon: "90D",
    compareCdi: true,
    capital: null,
    wallets: [],
    catalog: [],
    risk: null,
    guide: null,
    activeTab: "tab-overview",
  };

  function getActiveWalletId() {
    const wid = Number(state.activeWalletId);
    return Number.isInteger(wid) && wid > 0 ? wid : null;
  }

  function setActiveWalletId(walletId) {
    const parsed = Number(walletId);
    const valid = Number.isInteger(parsed) && parsed > 0 ? parsed : null;
    state.activeWalletId = valid;
    try {
      if (valid !== null) {
        window.sessionStorage.setItem(SESSION_WALLET_KEY, String(valid));
      } else {
        window.sessionStorage.removeItem(SESSION_WALLET_KEY);
      }
    } catch (_err) {
    }
    return valid;
  }

  function withWalletQuery(basePath, extraParams) {
    const rawPath = String(basePath || "");
    const qIdx = rawPath.indexOf("?");
    const pathname = qIdx >= 0 ? rawPath.slice(0, qIdx) : rawPath;
    const search = new window.URLSearchParams(qIdx >= 0 ? rawPath.slice(qIdx + 1) : "");
    const wid = getActiveWalletId();
    if (wid !== null && !search.has("wallet_id")) {
      search.set("wallet_id", String(wid));
    }
    if (extraParams && typeof extraParams === "object") {
      Object.keys(extraParams).forEach(function (k) {
        const val = extraParams[k];
        if (val !== undefined && val !== null && val !== "") {
          search.set(k, String(val));
        }
      });
    }
    const qs = search.toString();
    return qs ? pathname + "?" + qs : pathname;
  }

  function withWalletBody(bodyObj) {
    const copy = Object.assign({}, bodyObj || {});
    const wid = getActiveWalletId();
    if (wid !== null && (copy.wallet_id === undefined || copy.wallet_id === null)) {
      copy.wallet_id = wid;
    }
    return copy;
  }

  function esc(val) {
    return String(val === null || val === undefined ? "" : val)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  const brlFormatter = new Intl.NumberFormat("pt-BR", {
    style: "currency",
    currency: "BRL",
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  });

  function formatBRL(value) {
    const num = Number(value);
    return brlFormatter.format(Number.isFinite(num) ? num : 0);
  }

  function formatPct(value, digits, forceSign) {
    const d = typeof digits === "number" ? digits : 2;
    const num = Number(value);
    const safe = Number.isFinite(num) ? num : 0;
    const prefix = forceSign && safe > 0 ? "+" : "";
    return prefix + safe.toFixed(d).replace(".", ",") + "%";
  }

  function formatDateTime(isoStr) {
    if (!isoStr) {
      return "—";
    }
    const raw = String(isoStr);
    const parsed = new Date(raw);
    if (Number.isNaN(parsed.getTime())) {
      return raw.slice(0, 19).replace("T", " ");
    }
    return parsed.toLocaleString("pt-BR", {
      day: "2-digit",
      month: "2-digit",
      year: "numeric",
      hour: "2-digit",
      minute: "2-digit",
      second: "2-digit",
    });
  }

  function toast(message, level) {
    const stack = document.getElementById("toast-stack");
    if (!stack) {
      return;
    }
    const kind = level || "success";
    const item = document.createElement("div");
    item.className = "toast-item toast-" + kind;
    item.textContent = String(message || "");
    stack.appendChild(item);
    window.setTimeout(function () {
      if (item.parentNode) {
        item.parentNode.removeChild(item);
      }
    }, 4500);
  }

  let modalStackCounter = 100;

  function openModal(modalId) {
    const el = document.getElementById(modalId);
    if (el) {
      modalStackCounter += 2;
      const targetZ = modalId === "modal-step-up" ? 900 + modalStackCounter : modalStackCounter;
      el.style.zIndex = String(targetZ);
      el.hidden = false;
    }
  }

  function closeModal(modalId) {
    const el = document.getElementById(modalId);
    if (el) {
      el.hidden = true;
      el.style.zIndex = "";
    }
  }

  function getCachedStepUpToken() {
    if (!state.stepUpToken) {
      return "";
    }
    if (Date.now() >= state.stepUpExpiresAtMs - 3000) {
      state.stepUpToken = "";
      state.stepUpExpiresAtMs = 0;
      return "";
    }
    return state.stepUpToken;
  }

  function setCachedStepUpToken(token, expiresInSeconds) {
    const ttl = Math.max(10, Number(expiresInSeconds) || 180);
    state.stepUpToken = String(token || "");
    state.stepUpExpiresAtMs = Date.now() + ttl * 1000;
  }

  function clearStepUpToken() {
    state.stepUpToken = "";
    state.stepUpExpiresAtMs = 0;
  }

  function extractErrorMessage(data, status) {
    if (!data) {
      return "Falha HTTP " + status;
    }
    const detail = data.detail;
    if (typeof detail === "string") {
      return detail;
    }
    if (detail && typeof detail === "object") {
      if (typeof detail.message === "string") {
        return detail.message;
      }
      if (Array.isArray(detail) && detail.length > 0) {
        return detail
          .map(function (entry) {
            return entry && entry.msg ? entry.msg : JSON.stringify(entry);
          })
          .join("; ");
      }
    }
    if (typeof data.message === "string") {
      return data.message;
    }
    return "Erro inesperado (" + status + ")";
  }

  async function apiFetch(path, options) {
    const opts = Object.assign({}, options || {});
    const method = String(opts.method || "GET").toUpperCase();
    const headers = Object.assign({ Accept: "application/json" }, opts.headers || {});

    if (opts.body !== undefined && opts.body !== null && !headers["Content-Type"]) {
      headers["Content-Type"] = "application/json";
    }

    if (method === "POST" || method === "PUT" || method === "PATCH" || method === "DELETE") {
      if (state.csrfToken) {
        headers["X-CSRF-Token"] = state.csrfToken;
      }
    }

    if (opts.requireStepUp && !getCachedStepUpToken() && typeof window.CortexApp.promptStepUp === "function") {
      const freshToken = await window.CortexApp.promptStepUp();
      if (!freshToken) {
        const cancelErr = new Error("Confirmação Step-Up cancelada.");
        cancelErr.cancelled = true;
        throw cancelErr;
      }
    }

    const activeStepUp = getCachedStepUpToken();
    if (activeStepUp && !headers["X-Step-Up-Token"]) {
      headers["X-Step-Up-Token"] = activeStepUp;
    }

    const fetchConfig = {
      method: method,
      headers: headers,
      credentials: "same-origin",
    };

    if (opts.signal) {
      fetchConfig.signal = opts.signal;
    }

    if (opts.body !== undefined && opts.body !== null) {
      fetchConfig.body = typeof opts.body === "string" ? opts.body : JSON.stringify(opts.body);
    }

    let resp;
    try {
      resp = await window.fetch(path, fetchConfig);
    } catch (netErr) {
      if (netErr && netErr.name === "AbortError") {
        netErr.aborted = true;
      }
      throw netErr;
    }

    let data = null;
    try {
      data = await resp.json();
    } catch (_err) {
      data = null;
    }

    if (data && typeof data.csrf_token === "string" && data.csrf_token) {
      state.csrfToken = data.csrf_token;
    }

    if (resp.status === 401) {
      const keepOnPage =
        path.indexOf("/api/security/step-up") === 0 ||
        path.indexOf("/api/security/password/change") === 0;
      if (!keepOnPage) {
        window.location.href = "/login";
      }
      const err401 = new Error(extractErrorMessage(data, 401));
      err401.status = 401;
      err401.payload = data;
      throw err401;
    }

    const detailObj = data && data.detail && typeof data.detail === "object" ? data.detail : null;
    if (resp.status === 403 && detailObj && detailObj.code === "MUST_CHANGE_PASSWORD") {
      window.location.href = "/login";
      const errMustChange = new Error(extractErrorMessage(data, 403));
      errMustChange.status = 403;
      throw errMustChange;
    }

    if (
      resp.status === 403 &&
      detailObj &&
      detailObj.code === "STEP_UP_REQUIRED" &&
      !opts._retriedStepUp &&
      typeof window.CortexApp.promptStepUp === "function"
    ) {
      clearStepUpToken();
      const grantedToken = await window.CortexApp.promptStepUp();
      if (!grantedToken) {
        const abortErr = new Error("Confirmação Step-Up cancelada.");
        abortErr.cancelled = true;
        throw abortErr;
      }
      return apiFetch(path, Object.assign({}, opts, { _retriedStepUp: true }));
    }

    if (!resp.ok) {
      const httpErr = new Error(extractErrorMessage(data, resp.status));
      httpErr.status = resp.status;
      httpErr.payload = data;
      throw httpErr;
    }

    return data;
  }

  document.addEventListener("click", function (ev) {
    const closeBtn = ev.target.closest("[data-close-modal]");
    if (closeBtn) {
      const targetId = closeBtn.getAttribute("data-close-modal");
      if (targetId) {
        closeModal(targetId);
      }
    }
  });

  document.addEventListener("keydown", function (ev) {
    if (ev.key !== "Escape") {
      return;
    }
    const openModals = Array.prototype.slice.call(
      document.querySelectorAll(".modal-backdrop:not([hidden])")
    );
    if (openModals.length === 0) {
      return;
    }
    openModals.sort(function (a, b) {
      const za = Number(window.getComputedStyle(a).zIndex) || 0;
      const zb = Number(window.getComputedStyle(b).zIndex) || 0;
      return zb - za;
    });
    const topModal = openModals[0];
    if (topModal.id === "modal-step-up") {
      const cancelStep = document.getElementById("btn-cancel-step-up");
      if (cancelStep) {
        cancelStep.click();
      } else {
        closeModal("modal-step-up");
      }
      return;
    }
    if (topModal.id) {
      closeModal(topModal.id);
    }
  });

  window.CortexApp = {
    state: state,
    esc: esc,
    formatBRL: formatBRL,
    formatPct: formatPct,
    formatDateTime: formatDateTime,
    toast: toast,
    openModal: openModal,
    closeModal: closeModal,
    getActiveWalletId: getActiveWalletId,
    setActiveWalletId: setActiveWalletId,
    withWalletQuery: withWalletQuery,
    withWalletBody: withWalletBody,
    getCachedStepUpToken: getCachedStepUpToken,
    setCachedStepUpToken: setCachedStepUpToken,
    clearStepUpToken: clearStepUpToken,
    apiFetch: apiFetch,
    promptStepUp: null,
    refreshAll: null,
    abortPendingRefresh: null,
    getEquityCurveParams: null,
    switchTab: null,
  };
})();
