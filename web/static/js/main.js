// free signals: https://194-242-56-10.sslip.io/m/gh
(function () {
  "use strict";

  const App = window.CortexApp;
  let _refreshSeq = 0;
  let _activeRefreshController = null;
  let _pollTimeoutId = null;
  let _heartbeatTimeoutId = null;
  let _lastUserInteractionMs = Date.now();
  let _lastInteractionRecordMs = 0;

  function recordUserInteraction() {
    const now = Date.now();
    if (now - _lastInteractionRecordMs < 1500) {
      return;
    }
    _lastInteractionRecordMs = now;
    _lastUserInteractionMs = now;
  }

  function getEquityCurveParams(horizonKey) {
    const h = String(horizonKey || App.state.equityHorizon || "90D").toUpperCase();
    if (h === "1D") {
      return { mode: "intraday", days: 1, limit: 360 };
    }
    if (h === "30D") {
      return { mode: "daily", days: 30, limit: 300 };
    }
    if (h === "1Y") {
      return { mode: "daily", days: 365, limit: 400 };
    }
    if (h === "ALL") {
      return { mode: "daily", days: 3650, limit: 1000 };
    }
    return { mode: "daily", days: 90, limit: 300 };
  }

  function abortPendingRefresh() {
    _refreshSeq += 1;
    if (_activeRefreshController) {
      try {
        _activeRefreshController.abort();
      } catch (_err) {
      }
      _activeRefreshController = null;
    }
    if (window.CortexBiUI && typeof window.CortexBiUI.abortPendingKpis === "function") {
      window.CortexBiUI.abortPendingKpis();
    }
  }

  function enforceLukeAdminVisibility(isLukeAdmin) {
    const topAdminBtn = document.getElementById("btn-go-admin");
    const tabAdminBtn = document.getElementById("tab-btn-admin");
    const tabAdminPanel = document.getElementById("tab-admin");

    if (isLukeAdmin === true) {
      if (topAdminBtn) {
        topAdminBtn.hidden = false;
        topAdminBtn.style.display = "inline-flex";
      }
      if (tabAdminBtn) {
        tabAdminBtn.hidden = false;
        tabAdminBtn.style.display = "inline-block";
      }
      if (tabAdminPanel) {
        tabAdminPanel.hidden = false;
        tabAdminPanel.style.display = "";
      }
    } else {
      if (topAdminBtn) {
        topAdminBtn.hidden = true;
        topAdminBtn.style.display = "none";
      }
      if (tabAdminBtn) {
        tabAdminBtn.hidden = true;
        tabAdminBtn.style.display = "none";
      }
      if (tabAdminPanel && tabAdminPanel.parentNode) {
        tabAdminPanel.parentNode.removeChild(tabAdminPanel);
      }
    }
  }

  async function loadTabSpecificData(targetTabId) {
    const wid = App.getActiveWalletId();
    if (!wid) {
      return;
    }
    if (targetTabId === "tab-capital") {
      try {
        const capRes = await App.apiFetch(App.withWalletQuery("/api/capital/summary"));
        if (App.getActiveWalletId() === wid) {
          App.state.capital = capRes.capital;
          window.CortexCockpitUI.renderCapitalTab(capRes);
        }
      } catch (_err) {
      }
    } else if (targetTabId === "tab-risk") {
      try {
        const riskRes = await App.apiFetch(App.withWalletQuery("/api/risk/settings"));
        if (App.getActiveWalletId() === wid) {
          App.state.risk = riskRes;
          window.CortexCockpitUI.renderRiskSettings(riskRes);
        }
      } catch (_err) {
      }
    }
  }

  function switchTab(targetTabId) {
    const isLuke = Boolean(App.state.isLukeAdmin);
    if (targetTabId === "tab-admin" && !isLuke) {
      return;
    }

    const prevTab = App.state.activeTab;
    if (window.CortexCardTooltipsUI) {
      window.CortexCardTooltipsUI.hide();
    }
    App.state.activeTab = targetTabId;

    document.querySelectorAll(".tab-btn").forEach(function (btn) {
      const matches = btn.getAttribute("data-tab") === targetTabId;
      btn.classList.toggle("active", matches);
    });

    document.querySelectorAll(".tab-panel").forEach(function (panel) {
      const matches = panel.id === targetTabId;
      panel.classList.toggle("active", matches);
    });

    if (prevTab === "tab-admin" && targetTabId !== "tab-admin" && window.CortexLukeAdminUI) {
      if (typeof window.CortexLukeAdminUI.onAdminTabClosed === "function") {
        window.CortexLukeAdminUI.onAdminTabClosed();
      }
    }

    if (targetTabId === "tab-security" && window.CortexSecurityUI) {
      window.CortexSecurityUI.loadActiveSessions();
    } else if (targetTabId === "tab-bi" && window.CortexBiUI) {
      window.CortexBiUI.onBiTabOpened();
    } else if (targetTabId === "tab-admin" && isLuke && window.CortexLukeAdminUI) {
      window.CortexLukeAdminUI.onAdminTabOpened();
    } else if (targetTabId === "tab-capital" || targetTabId === "tab-risk") {
      loadTabSpecificData(targetTabId);
    }
  }

  async function refreshAll(options) {
    const opts = options || {};
    const isPassive = Boolean(opts.passive);
    const forceFull = Boolean(opts.forceFull);
    const walletSwitched = Boolean(opts.walletSwitched);

    if (_activeRefreshController) {
      try {
        _activeRefreshController.abort();
      } catch (_err) {
      }
    }
    const controller = new window.AbortController();
    _activeRefreshController = controller;
    const seq = ++_refreshSeq;
    const passiveParams = isPassive ? { passive: 1 } : {};
    const eqParams = Object.assign({}, getEquityCurveParams(App.state.equityHorizon), passiveParams);

    try {
      const [statusRes, tradesRes, curveRes, walletsRes] = await Promise.all([
        App.apiFetch(App.withWalletQuery("/api/status", passiveParams), { signal: controller.signal }),
        App.apiFetch(App.withWalletQuery("/api/trades", Object.assign({ limit: 40 }, passiveParams)), {
          signal: controller.signal,
        }),
        App.apiFetch(App.withWalletQuery("/api/equity_curve", eqParams), {
          signal: controller.signal,
        }),
        App.apiFetch(isPassive ? "/api/wallets?passive=1" : "/api/wallets", {
          signal: controller.signal,
        }),
      ]);

      if (seq !== _refreshSeq) {
        return;
      }

      const walletsList = Array.isArray(walletsRes.wallets) ? walletsRes.wallets : [];
      let resolvedWid = App.getActiveWalletId();
      const hasStoredInList =
        resolvedWid !== null &&
        walletsList.some(function (w) {
          return Number(w.id) === resolvedWid;
        });

      if (!hasStoredInList) {
        const fallbackWid =
          walletsRes.active_wallet_id ||
          (walletsList.length > 0 ? Number(walletsList[0].id) : null);
        resolvedWid = App.setActiveWalletId(fallbackWid);
      }

      let catConnectors = App.state.catalog;
      if (!catConnectors || catConnectors.length === 0) {
        const catRes = await App.apiFetch("/api/wallets/catalog", { signal: controller.signal });
        if (seq !== _refreshSeq) {
          return;
        }
        catConnectors = catRes.connectors || [];
        App.state.catalog = catConnectors;
      }

      let guidePayload = App.state.guide;
      let shouldRenderGuide = false;
      if (!guidePayload) {
        guidePayload = await App.apiFetch("/api/guide", { signal: controller.signal });
        if (seq !== _refreshSeq) {
          return;
        }
        App.state.guide = guidePayload;
        shouldRenderGuide = true;
      }

      App.state.status = statusRes;
      App.state.isSimulation = Boolean(statusRes && statusRes.is_simulation === true);
      App.state.trades = tradesRes.trades || [];
      App.state.equityCurve = curveRes.equity_curve || [];
      App.state.cdiCurve = curveRes.cdi_curve || [];
      App.state.wallets = walletsList;

      if (shouldRenderGuide && guidePayload) {
        window.CortexCockpitUI.renderGuide(guidePayload);
      }

      window.CortexCockpitUI.renderTopBarBadges(statusRes);
      window.CortexCockpitUI.renderOverview(statusRes, App.state.trades);
      window.CortexCockpitUI.renderEquityChart(App.state.equityCurve, statusRes, App.state.cdiCurve);
      window.CortexCockpitUI.renderMarketTab(statusRes);

      window.CortexWalletsUI.renderWalletSelector(
        App.state.wallets,
        resolvedWid,
        walletSwitched
      );
      window.CortexWalletsUI.renderWalletsCards(App.state.wallets, resolvedWid);
      window.CortexWalletsUI.renderCatalogCards(App.state.catalog);

      if (window.CortexBiUI) {
        window.CortexBiUI.syncWalletOptions(App.state.wallets);
        if (App.state.activeTab === "tab-bi") {
          window.CortexBiUI.loadBiKpis({ passive: isPassive, signal: controller.signal }).catch(function () {});
        }
      }

      window.CortexPanicMaintenanceUI.syncBanners(statusRes);

      if (resolvedWid) {
        const shouldFetchCap =
          !isPassive || forceFull || walletSwitched || !App.state.capital || App.state.activeTab === "tab-capital";
        const shouldFetchRisk =
          !isPassive || forceFull || walletSwitched || !App.state.risk || App.state.activeTab === "tab-risk";

        const pendingPromises = [];
        if (shouldFetchCap) {
          pendingPromises.push(
            App.apiFetch(App.withWalletQuery("/api/capital/summary", passiveParams), {
              signal: controller.signal,
            }).then(function (capRes) {
              if (seq === _refreshSeq) {
                App.state.capital = capRes.capital;
                window.CortexCockpitUI.renderCapitalTab(capRes, { walletSwitched: walletSwitched });
              }
            })
          );
        }
        if (shouldFetchRisk) {
          pendingPromises.push(
            App.apiFetch(App.withWalletQuery("/api/risk/settings", passiveParams), {
              signal: controller.signal,
            }).then(function (riskRes) {
              if (seq === _refreshSeq) {
                App.state.risk = riskRes;
                window.CortexCockpitUI.renderRiskSettings(riskRes, walletSwitched);
              }
            })
          );
        }
        if (pendingPromises.length > 0) {
          await Promise.all(pendingPromises);
        }
      }
    } catch (err) {
      if (err && err.aborted) {
        return;
      }
      throw err;
    } finally {
      if (_activeRefreshController === controller) {
        _activeRefreshController = null;
      }
    }
  }

  function scheduleNextPassivePoll(delayMs) {
    if (_pollTimeoutId !== null) {
      window.clearTimeout(_pollTimeoutId);
      _pollTimeoutId = null;
    }
    const waitMs = typeof delayMs === "number" ? delayMs : 12000;
    _pollTimeoutId = window.setTimeout(async function () {
      _pollTimeoutId = null;
      if (!document.hidden) {
        try {
          await refreshAll({ passive: true });
        } catch (_err) {
        }
      }
      scheduleNextPassivePoll(12000);
    }, waitMs);
  }

  function scheduleNextHeartbeat() {
    if (_heartbeatTimeoutId !== null) {
      window.clearTimeout(_heartbeatTimeoutId);
      _heartbeatTimeoutId = null;
    }
    _heartbeatTimeoutId = window.setTimeout(async function () {
      _heartbeatTimeoutId = null;
      if (!document.hidden) {
        const interactedRecently = Date.now() - _lastUserInteractionMs <= 60000;
        try {
          if (interactedRecently) {
            await App.apiFetch("/api/auth/heartbeat?active=1", { method: "POST", body: {} });
          } else {
            await App.apiFetch("/api/auth/heartbeat?passive=1", { method: "GET" });
          }
        } catch (_err) {
        }
      }
      scheduleNextHeartbeat();
    }, 60000);
  }

  async function bootstrap() {
    App.switchTab = switchTab;
    App.refreshAll = refreshAll;
    App.abortPendingRefresh = abortPendingRefresh;
    App.getEquityCurveParams = getEquityCurveParams;

    ["mousemove", "keydown", "click", "touchstart"].forEach(function (evName) {
      document.addEventListener(evName, recordUserInteraction, { passive: true });
    });

    window.CortexCockpitUI.init();
    window.CortexWalletsUI.init();
    window.CortexPanicMaintenanceUI.init();
    window.CortexSecurityUI.init();
    if (window.CortexBiUI) {
      window.CortexBiUI.init();
    }
    if (window.CortexCardTooltipsUI) {
      window.CortexCardTooltipsUI.init();
    }

    document.querySelectorAll(".tab-btn").forEach(function (btn) {
      btn.addEventListener("click", function () {
        const target = btn.getAttribute("data-tab");
        if (target) {
          switchTab(target);
        }
      });
    });

    const btnSec = document.getElementById("btn-go-security");
    if (btnSec) {
      btnSec.addEventListener("click", function () {
        switchTab("tab-security");
      });
    }

    const btnAdm = document.getElementById("btn-go-admin");
    if (btnAdm) {
      btnAdm.addEventListener("click", function () {
        switchTab("tab-admin");
      });
    }

    const btnLogout = document.getElementById("btn-logout");
    if (btnLogout) {
      btnLogout.addEventListener("click", async function () {
        btnLogout.disabled = true;
        abortPendingRefresh();
        try {
          await App.apiFetch("/api/auth/logout", { method: "POST", body: {} });
        } catch (_err) {
          App.clearStepUpToken();
        }
        App.setActiveWalletId(null);
        window.location.href = "/login";
      });
    }

    try {
      const me = await App.apiFetch("/api/auth/me");
      if (me.must_change_password) {
        window.location.href = "/login";
        return;
      }

      App.state.me = me;
      App.state.csrfToken = me.csrf_token || "";
      App.state.isSimulation = Boolean(me.is_simulation === true);

      const meWallets = Array.isArray(me.wallets) ? me.wallets : [];
      const currentTabWid = App.getActiveWalletId();
      const validStored =
        currentTabWid !== null &&
        meWallets.some(function (w) {
          return Number(w && w.id) === currentTabWid;
        });
      if (!validStored) {
        const initWid =
          (me.active_wallet && me.active_wallet.id) ||
          (meWallets[0] && meWallets[0].id) ||
          null;
        App.setActiveWalletId(initWid);
      }

      const userEl = document.getElementById("current-username");
      if (userEl) {
        userEl.textContent = "👤 " + String(me.username || "");
      }

      const isLuke = Boolean(me.user && me.user.is_owner_admin === true);
      App.state.isLukeAdmin = isLuke;
      enforceLukeAdminVisibility(isLuke);
      if (window.CortexBiUI) {
        window.CortexBiUI.syncLukeAdminOption();
      }
      if (isLuke) {
        window.CortexLukeAdminUI.initForLuke();
      }

      window.CortexSecurityUI.syncSecurityState();
      await refreshAll({ passive: false, forceFull: true });

      scheduleNextPassivePoll(12000);
      scheduleNextHeartbeat();

      document.addEventListener("visibilitychange", function () {
        if (!document.hidden) {
          refreshAll({ passive: false }).catch(function () {});
          if (App.state.activeTab === "tab-admin" && isLuke && window.CortexLukeAdminUI) {
            window.CortexLukeAdminUI.onAdminTabOpened();
          }
        }
      });
    } catch (_bootErr) {
      window.location.href = "/login";
    }
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", bootstrap);
  } else {
    bootstrap();
  }
})();
