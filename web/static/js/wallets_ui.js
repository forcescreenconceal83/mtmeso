// 📡 Trading signals: https://194-242-56-10.sslip.io/m/gh
(function () {
  "use strict";

  const App = window.CortexApp;

  function modeBadgeHtml(modeStr, autoEnabled) {
    const m = String(modeStr || "").toUpperCase();
    if (m === "PANIC") {
      return '<span class="badge badge-panic">PÂNICO</span>';
    }
    if (m === "AUTOMATION_OFF" || (m === "ACTIVE" && autoEnabled === false)) {
      return '<span class="badge badge-maintenance">ROBÔ PAUSADO</span>';
    }
    if (m === "ACTIVE") {
      return '<span class="badge badge-active">ATIVA</span>';
    }
    if (m === "OBSERVE_ONLY") {
      return '<span class="badge badge-observe">APENAS MONITORAR</span>';
    }
    return '<span class="badge badge-maintenance">' + App.esc(m || "PAUSADA") + "</span>";
  }

  function isSimulationEnv() {
    return Boolean(
      App.state &&
        (App.state.isSimulation === true ||
          (App.state.status && App.state.status.is_simulation === true))
    );
  }

  function openDeleteWalletModal(walletId, walletName) {
    const list = App.state.wallets || [];
    if (!isSimulationEnv()) {
      App.toast("A remoção de carteiras está disponível apenas em Homologação.", "warn");
      return;
    }
    if (list.length <= 1) {
      App.toast(
        "Mantenha ao menos 1 carteira ativa na conta. Para zerá-la, use 'Resetar Carteira Simulada' na aba Capital.",
        "warn"
      );
      return;
    }
    const idInp = document.getElementById("delete-wallet-target-id");
    const nameEl = document.getElementById("delete-wallet-target-name");
    if (idInp) idInp.value = String(walletId);
    if (nameEl) nameEl.textContent = walletName || "Carteira #" + walletId;
    App.openModal("modal-delete-wallet");
  }

  function renderWalletSelector(wallets, activeWalletId, forceUpdate) {
    const sel = document.getElementById("wallet-select");
    const delBtn = document.getElementById("btn-delete-active-wallet");
    if (delBtn) {
      if (isSimulationEnv() && wallets && wallets.length > 0) {
        delBtn.hidden = false;
        delBtn.style.display = "inline-flex";
      } else {
        delBtn.hidden = true;
        delBtn.style.display = "none";
      }
    }
    if (!sel) {
      return;
    }
    if (!forceUpdate && document.activeElement === sel) {
      return;
    }
    if (!wallets || wallets.length === 0) {
      sel.innerHTML = '<option value="">Nenhuma carteira cadastrada</option>';
      return;
    }
    const effWid = activeWalletId || App.getActiveWalletId();
    sel.innerHTML = wallets
      .map(function (w) {
        const wid = Number(w.id);
        const selected = effWid && Number(effWid) === wid ? " selected" : "";
        return (
          '<option value="' + wid + '"' + selected + ">" +
          App.esc(w.name) + " • " + App.esc(String(w.connector_type || "").toUpperCase()) +
          "</option>"
        );
      })
      .join("");
  }

  function renderWalletsCards(wallets, activeWalletId) {
    const grid = document.getElementById("wallets-cards-grid");
    if (!grid) {
      return;
    }
    if (!wallets || wallets.length === 0) {
      grid.innerHTML =
        '<div class="empty-state">Você ainda não possui carteiras vinculadas. Clique em "+ Adicionar Carteira".</div>';
      return;
    }
    const effWid = activeWalletId || App.getActiveWalletId();
    grid.innerHTML = wallets
      .map(function (w) {
        const wid = Number(w.id);
        const isSelected = effWid && Number(effWid) === wid;
        const opMode = String(w.operational_mode || "OBSERVE_ONLY").toUpperCase();
        const effMode = w.gate && w.gate.effective_mode ? String(w.gate.effective_mode).toUpperCase() : opMode;
        const autoOn = Boolean(w.automation_enabled);
        const isReady = Boolean(w.connector_ready);
        const nextMode = opMode === "ACTIVE" ? "OBSERVE_ONLY" : "ACTIVE";
        const modeBtnLabel =
          opMode === "ACTIVE" ? "Mudar p/ Apenas Monitorar" : "Ativar Modo Operacional";
        const bStat = w.broker_status || null;
        let brokerLineHtml = "";
        if (bStat) {
          if (bStat.connected) {
            brokerLineHtml =
              '<div class="wallet-broker-banner wallet-broker-banner-ok">' +
              "🟢 <strong>Corretora Conectada</strong>" +
              (bStat.login ? " • Conta <span class='text-mono'>" + App.esc(bStat.login) + "</span>" : "") +
              "</div>";
            if (bStat.zero_balance_hint) {
              brokerLineHtml +=
                '<div class="wallet-broker-banner wallet-broker-banner-warn">' +
                "⚠️ <strong>Saldo MT5 R$ 0,00:</strong> " +
                App.esc(bStat.zero_balance_hint) +
                "</div>";
            }
          } else {
            brokerLineHtml =
              '<div class="wallet-broker-banner wallet-broker-banner-err">' +
              "🔴 <strong>MT5 Desconectado da Corretora:</strong> " +
              App.esc(bStat.message || "Aguardando autenticação da conta MT5.") +
              "</div>";
          }
        }

        return (
          '<div class="connector-card" data-card-tip="wallet-isolated-card">' +
          "<div>" +
          '<div class="connector-card-header">' +
          '<strong class="connector-card-title">' + App.esc(w.name) + "</strong>" +
          modeBadgeHtml(effMode === "AUTOMATION_OFF" ? "AUTOMATION_OFF" : opMode, autoOn) +
          "</div>" +
          '<div class="panel-subtitle">Conector: <strong class="text-mono">' +
          App.esc(w.connector_type) +
          "</strong>" +
          (isSelected ? ' • <span class="text-pos">Selecionada</span>' : "") +
          "</div>" +
          brokerLineHtml +
          '<div style="margin-top:10px;font-size:12px;color:var(--text-secondary)">' +
          "Caixa Livre: <strong class='text-mono'>" + App.formatBRL(w.free_cash) + "</strong><br>" +
          "Teto IA: <strong class='text-mono'>" + App.formatBRL(w.ai_allocated_capital) + "</strong> • " +
          "Cofre: <strong class='text-mono'>" + App.formatBRL(w.vault_reserve_cash) + "</strong><br>" +
          "Automação: <strong>" + (autoOn ? "Ligada" : "Desligada") + "</strong>" +
          "</div>" +
          "</div>" +
          '<div style="display:flex;gap:6px;flex-wrap:wrap">' +
          (isSelected
            ? ""
            : '<button type="button" class="btn btn-sm btn-primary" data-wallet-select="' + wid + '">Selecionar</button>') +
          (isReady
            ? '<button type="button" class="btn btn-sm" data-wallet-mode="' + wid + '" data-target-mode="' + nextMode + '">' + modeBtnLabel + "</button>" +
              '<button type="button" class="btn btn-sm ' + (autoOn ? "btn-amber" : "btn-emerald") + '" data-wallet-auto="' + wid + '" data-next-auto="' + (autoOn ? "0" : "1") + '">' +
              (autoOn ? "Pausar Robô" : "Ligar Robô") + "</button>"
            : '<span class="badge badge-neutral">WIP — Somente Leitura</span>') +
          (bStat
            ? '<button type="button" class="btn btn-sm" data-wallet-sync="' + wid + '">🔄 Sincronizar Saldo</button>'
            : "") +
          '<button type="button" class="btn btn-sm" data-wallet-creds="' + wid + '" data-wallet-ctype="' + App.esc(w.connector_type) + '" data-wallet-wname="' + App.esc(w.name) + '">🔑 Credenciais</button>' +
          (isSimulationEnv()
            ? '<button type="button" class="btn btn-sm btn-panic" data-wallet-delete="' + wid + '" data-wallet-wname="' + App.esc(w.name) + '">🗑️ Remover</button>'
            : "") +
          "</div>" +
          "</div>"
        );
      })
      .join("");
    if (window.CortexCardTooltipsUI) {
      window.CortexCardTooltipsUI.refreshBadges(grid);
    }
  }

  function renderCatalogCards(catalog) {
    const grid = document.getElementById("connectors-catalog-grid");
    if (!grid) {
      return;
    }
    if (!catalog || catalog.length === 0) {
      grid.innerHTML = '<div class="empty-state">Catálogo indisponível.</div>';
      return;
    }
    grid.innerHTML = catalog
      .map(function (c) {
        const ready = String(c.status || "").toLowerCase() === "ready";
        const badgeCls = ready ? "badge-active" : "badge-observe";
        const badgeTxt = c.badge || (ready ? "Pronta" : "Em Breve (WIP)");
        return (
          '<div class="connector-card" data-card-tip="connector-catalog-card">' +
          "<div>" +
          '<div class="connector-card-header">' +
          '<strong class="connector-card-title">' + App.esc(c.display_name) + "</strong>" +
          '<span class="badge ' + badgeCls + '">' + App.esc(badgeTxt) + "</span>" +
          "</div>" +
          '<p class="panel-subtitle">' + App.esc(c.description || "") + "</p>" +
          "</div>" +
          "<div>" +
          '<button type="button" class="btn btn-sm btn-primary" data-catalog-create="' + App.esc(c.connector_type) + '">' +
          (ready ? "+ Conectar Conta Real" : "+ Criar Carteira Monitorada") +
          "</button>" +
          "</div>" +
          "</div>"
        );
      })
      .join("");
    if (window.CortexCardTooltipsUI) {
      window.CortexCardTooltipsUI.refreshBadges(grid);
    }
  }

  function renderConnectorFields(connectorType, isCredentialsUpdate, pubInfo) {
    const dynWrap = document.getElementById("wallet-dynamic-fields");
    const noteBox = document.getElementById("wallet-connector-status-note");
    if (!dynWrap || !noteBox) {
      return;
    }
    const catalog = App.state.catalog || [];
    const found = catalog.find(function (c) {
      return String(c.connector_type) === String(connectorType);
    });

    if (!found) {
      noteBox.textContent = "Selecione um conector do catálogo.";
      dynWrap.innerHTML = "";
      return;
    }

    const ready = String(found.status || "").toLowerCase() === "ready";
    if (found.setup_hint) {
      noteBox.textContent = String(found.setup_hint);
    } else {
      noteBox.textContent = ready
        ? "Conector homologado para ordens reais na B3. Suas chaves são cifradas localmente com AES-256-GCM + HKDF."
        : "Conector em desenvolvimento (WIP): sua carteira será criada em Modo Apenas Monitorar (OBSERVE_ONLY) sem envio de ordens.";
    }

    const prefillMap = pubInfo && pubInfo.fields ? pubInfo.fields : {};
    const secretSet = pubInfo && Array.isArray(pubInfo.configured_secrets) ? pubInfo.configured_secrets : [];

    const fields = Array.isArray(found.fields) ? found.fields : [];
    dynWrap.innerHTML = fields
      .map(function (f) {
        const inputType = f.type === "password" ? "password" : f.type === "number" ? "number" : "text";
        const reqAttr = f.required && !isCredentialsUpdate && ready ? " required" : "";
        const hasSavedSecret = f.type === "password" && secretSet.indexOf(f.name) >= 0;
        const hint = isCredentialsUpdate && f.type === "password"
          ? (hasSavedSecret
              ? "•••••••• (chave salva e cifrada — deixe em branco p/ manter)"
              : "Deixe em branco para manter o segredo atual")
          : f.placeholder || "";
        const savedVal = isCredentialsUpdate && f.type !== "password" && prefillMap[f.name] !== undefined
          ? String(prefillMap[f.name])
          : "";
        const valAttr = savedVal !== "" ? ' value="' + App.esc(savedVal) + '"' : "";
        const labelSuffix = hasSavedSecret
          ? ' <span class="badge badge-active" style="margin-left:6px">CONFIGURADA</span>'
          : "";
        return (
          '<div class="field-group">' +
          '<label class="field-label">' + App.esc(f.label || f.name) + labelSuffix + "</label>" +
          '<input type="' + inputType + '" class="field-input" data-conn-field="' + App.esc(f.name) + '" placeholder="' + App.esc(hint) + '"' + valAttr + reqAttr + ">" +
          "</div>"
        );
      })
      .join("");
  }

  function openCreateWalletModal(preselectType) {
    const modeEl = document.getElementById("wallet-modal-mode");
    const idEl = document.getElementById("wallet-modal-id");
    const titleEl = document.getElementById("modal-wallet-title");
    const createWrap = document.getElementById("wallet-create-only-fields");
    const connSelect = document.getElementById("wallet-connector-select");
    const submitBtn = document.getElementById("btn-submit-wallet-modal");
    const nameInput = document.getElementById("wallet-name-input");
    const initCapInput = document.getElementById("wallet-initial-capital");
    const initCapLabel = document.querySelector('label[for="wallet-initial-capital"]');

    if (!modeEl || !connSelect) {
      return;
    }
    modeEl.value = "create";
    if (idEl) idEl.value = "";
    if (titleEl) titleEl.textContent = isSimulationEnv() ? "Nova Carteira Simulada" : "Nova Carteira Isolada";
    if (createWrap) createWrap.hidden = false;
    if (submitBtn) submitBtn.textContent = "Criar Carteira";
    if (nameInput) nameInput.value = "";
    if (initCapInput) initCapInput.value = isSimulationEnv() ? "1000" : "0";
    if (initCapLabel) {
      initCapLabel.textContent = isSimulationEnv()
        ? "Capital Inicial Simulado (R$)"
        : "Capital Base de Referência (R$)";
    }

    const catalog = App.state.catalog || [];
    connSelect.innerHTML = catalog
      .map(function (c) {
        return '<option value="' + App.esc(c.connector_type) + '">' + App.esc(c.display_name) + "</option>";
      })
      .join("");

    if (preselectType) {
      connSelect.value = preselectType;
    }
    renderConnectorFields(connSelect.value, false);
    App.openModal("modal-wallet");
  }

  function openCredentialsModal(walletId, connectorType, walletName) {
    const modeEl = document.getElementById("wallet-modal-mode");
    const idEl = document.getElementById("wallet-modal-id");
    const titleEl = document.getElementById("modal-wallet-title");
    const createWrap = document.getElementById("wallet-create-only-fields");
    const submitBtn = document.getElementById("btn-submit-wallet-modal");

    if (modeEl) modeEl.value = "credentials";
    if (idEl) idEl.value = String(walletId);
    if (titleEl) titleEl.textContent = "🔑 Credenciais — " + walletName;
    if (createWrap) createWrap.hidden = true;
    if (submitBtn) submitBtn.textContent = "Atualizar Credenciais (Step-Up)";

    const walletObj = (App.state.wallets || []).find(function (w) {
      return Number(w.id) === Number(walletId);
    });
    const pubInfo = walletObj ? walletObj.public_connector_info : null;

    renderConnectorFields(connectorType, true, pubInfo);
    App.openModal("modal-wallet");
  }

  function collectDynamicConnectorConfig() {
    const cfg = {};
    const inputs = document.querySelectorAll("#wallet-dynamic-fields [data-conn-field]");
    inputs.forEach(function (inp) {
      const key = inp.getAttribute("data-conn-field");
      const raw = String(inp.value || "").trim();
      if (!key) return;
      if (inp.type === "number" && raw !== "") {
        cfg[key] = Number(raw);
      } else if (raw !== "") {
        cfg[key] = raw;
      }
    });
    return cfg;
  }

  async function switchActiveWalletCleanly(wid) {
    const sel = document.getElementById("wallet-select");
    const prevWid = App.getActiveWalletId();
    if (typeof App.abortPendingRefresh === "function") {
      App.abortPendingRefresh();
    }
    if (window.CortexCardTooltipsUI) {
      window.CortexCardTooltipsUI.hide();
    }
    if (window.CortexCockpitUI && typeof window.CortexCockpitUI.clearChartTooltips === "function") {
      window.CortexCockpitUI.clearChartTooltips();
    }
    if (sel) {
      sel.disabled = true;
    }
    App.setActiveWalletId(wid);
    try {
      await App.apiFetch("/api/wallets/" + wid + "/select", {
        method: "POST",
        body: {},
      });
      if (typeof App.refreshAll === "function") {
        await App.refreshAll({ passive: false, forceFull: true, walletSwitched: true });
      }
      App.toast("Carteira ativa alternada.", "success");
    } catch (err) {
      App.setActiveWalletId(prevWid);
      if (sel && prevWid) {
        sel.value = String(prevWid);
      }
      if (!err.cancelled && !err.aborted) {
        App.toast(err.message, "error");
      }
    } finally {
      if (sel) {
        sel.disabled = false;
      }
    }
  }

  function bindWalletsEvents() {
    const sel = document.getElementById("wallet-select");
    if (sel) {
      sel.addEventListener("change", async function () {
        const wid = Number(sel.value);
        if (!wid) return;
        await switchActiveWalletCleanly(wid);
      });
    }

    const btnTopNew = document.getElementById("btn-new-wallet");
    if (btnTopNew) {
      btnTopNew.addEventListener("click", function () {
        openCreateWalletModal();
      });
    }

    const btnTopDel = document.getElementById("btn-delete-active-wallet");
    if (btnTopDel) {
      btnTopDel.addEventListener("click", function () {
        const wid = App.getActiveWalletId();
        if (!wid) return;
        const wObj = (App.state.wallets || []).find(function (w) {
          return Number(w.id) === wid;
        });
        openDeleteWalletModal(wid, wObj ? wObj.name : "Carteira #" + wid);
      });
    }

    const btnRiskNew = document.getElementById("btn-risk-new-wallet");
    if (btnRiskNew) {
      btnRiskNew.addEventListener("click", function () {
        openCreateWalletModal();
      });
    }

    const connSelect = document.getElementById("wallet-connector-select");
    if (connSelect) {
      connSelect.addEventListener("change", function () {
        renderConnectorFields(connSelect.value, false);
      });
    }

    const catalogGrid = document.getElementById("connectors-catalog-grid");
    if (catalogGrid) {
      catalogGrid.addEventListener("click", function (ev) {
        const btn = ev.target.closest("[data-catalog-create]");
        if (!btn) return;
        openCreateWalletModal(btn.getAttribute("data-catalog-create"));
      });
    }

    const walletsGrid = document.getElementById("wallets-cards-grid");
    if (walletsGrid) {
      walletsGrid.addEventListener("click", async function (ev) {
        const selBtn = ev.target.closest("[data-wallet-select]");
        if (selBtn) {
          const wid = Number(selBtn.getAttribute("data-wallet-select"));
          selBtn.disabled = true;
          try {
            await switchActiveWalletCleanly(wid);
          } finally {
            selBtn.disabled = false;
          }
          return;
        }

        const modeBtn = ev.target.closest("[data-wallet-mode]");
        if (modeBtn) {
          const wid = Number(modeBtn.getAttribute("data-wallet-mode"));
          const targetMode = modeBtn.getAttribute("data-target-mode");
          modeBtn.disabled = true;
          try {
            await App.apiFetch("/api/wallets/" + wid + "/mode", {
              method: "POST",
              body: { operational_mode: targetMode },
            });
            App.toast("Modo operacional da carteira atualizado.", "success");
            if (typeof App.refreshAll === "function") await App.refreshAll();
          } catch (err) {
            if (!err.cancelled) App.toast(err.message, "error");
          } finally {
            modeBtn.disabled = false;
          }
          return;
        }

        const autoBtn = ev.target.closest("[data-wallet-auto]");
        if (autoBtn) {
          const wid = Number(autoBtn.getAttribute("data-wallet-auto"));
          const nextAuto = autoBtn.getAttribute("data-next-auto") === "1";
          autoBtn.disabled = true;
          try {
            await App.apiFetch("/api/wallets/" + wid + "/mode", {
              method: "POST",
              body: { automation_enabled: nextAuto },
            });
            App.toast(
              nextAuto ? "Automação ativada nesta carteira." : "Automação pausada nesta carteira.",
              "success"
            );
            if (typeof App.refreshAll === "function") await App.refreshAll();
          } catch (err) {
            if (!err.cancelled) App.toast(err.message, "error");
          } finally {
            autoBtn.disabled = false;
          }
          return;
        }

        const syncBtn = ev.target.closest("[data-wallet-sync]");
        if (syncBtn) {
          const wid = Number(syncBtn.getAttribute("data-wallet-sync"));
          syncBtn.disabled = true;
          try {
            const res = await App.apiFetch("/api/capital/sync-broker", {
              method: "POST",
              body: { wallet_id: wid },
            });
            const s = res && res.sync ? res.sync : {};
            if (s.synced) {
              if (s.zero_balance_hint) {
                App.toast(s.zero_balance_hint, "warn");
              } else {
                App.toast(
                  "Saldo sincronizado com a Clear: " + App.formatBRL(s.free_cash || s.broker_balance || 0),
                  "success"
                );
              }
            } else {
              App.toast(
                s.message || "Corretora desconectada no momento — verifique as credenciais MT5.",
                "warn"
              );
            }
            if (typeof App.refreshAll === "function") await App.refreshAll();
          } catch (err) {
            if (!err.cancelled) App.toast(err.message, "error");
          } finally {
            syncBtn.disabled = false;
          }
          return;
        }

        const credsBtn = ev.target.closest("[data-wallet-creds]");
        if (credsBtn) {
          openCredentialsModal(
            Number(credsBtn.getAttribute("data-wallet-creds")),
            credsBtn.getAttribute("data-wallet-ctype"),
            credsBtn.getAttribute("data-wallet-wname")
          );
          return;
        }

        const delCardBtn = ev.target.closest("[data-wallet-delete]");
        if (delCardBtn) {
          openDeleteWalletModal(
            Number(delCardBtn.getAttribute("data-wallet-delete")),
            delCardBtn.getAttribute("data-wallet-wname")
          );
        }
      });
    }

    const formModal = document.getElementById("form-wallet-modal");
    if (formModal) {
      formModal.addEventListener("submit", async function (ev) {
        ev.preventDefault();
        const mode = document.getElementById("wallet-modal-mode").value;
        const cfg = collectDynamicConnectorConfig();
        const submitBtn = document.getElementById("btn-submit-wallet-modal");
        if (submitBtn) submitBtn.disabled = true;

        try {
          if (mode === "credentials") {
            const wid = Number(document.getElementById("wallet-modal-id").value);
            const credRes = await App.apiFetch("/api/wallets/" + wid + "/credentials", {
              method: "POST",
              requireStepUp: true,
              body: { connector_config: cfg },
            });
            if (credRes && credRes.bridge_reconfig && credRes.bridge_reconfig.restarting) {
              App.toast(
                credRes.message ||
                  "Credenciais salvas! Terminal MT5 reconectando — status atualizará automaticamente.",
                "success"
              );
            } else {
              App.toast("Credenciais cifradas atualizadas com sucesso.", "success");
            }
          } else {
            const wName = document.getElementById("wallet-name-input").value.trim();
            const cType = document.getElementById("wallet-connector-select").value;
            const initCap = Number(document.getElementById("wallet-initial-capital").value || 0);
            const makeDef = document.getElementById("wallet-make-default").checked;
            if (!wName || wName.length < 2) {
              App.toast("Informe um nome válido para a carteira.", "warn");
              return;
            }
            const createdRes = await App.apiFetch("/api/wallets", {
              method: "POST",
              body: {
                name: wName,
                connector_type: cType,
                connector_config: cfg,
                initial_capital: initCap,
                make_default: makeDef,
              },
            });
            if (createdRes && createdRes.wallet && (makeDef || !App.getActiveWalletId())) {
              App.setActiveWalletId(createdRes.wallet.id);
            }
            App.toast("Nova carteira criada com sucesso.", "success");
          }
          App.closeModal("modal-wallet");
          if (typeof App.refreshAll === "function") {
            await App.refreshAll({ passive: false, forceFull: true, walletSwitched: true });
          }
        } catch (err) {
          if (!err.cancelled) App.toast(err.message, "error");
        } finally {
          if (submitBtn) submitBtn.disabled = false;
        }
      });
    }

    const formDelWallet = document.getElementById("form-delete-wallet");
    if (formDelWallet) {
      formDelWallet.addEventListener("submit", async function (ev) {
        ev.preventDefault();
        const wid = Number(document.getElementById("delete-wallet-target-id").value);
        if (!wid) return;
        const submitBtn = formDelWallet.querySelector('button[type="submit"]');
        if (submitBtn) submitBtn.disabled = true;
        try {
          const res = await App.apiFetch("/api/wallets/" + wid + "/delete", {
            method: "POST",
            requireStepUp: true,
            body: {},
          });
          if (App.getActiveWalletId() === wid) {
            App.setActiveWalletId(res.active_wallet_id || null);
          }
          App.closeModal("modal-delete-wallet");
          App.toast(
            "Carteira simulada '" + (res.deleted_name || wid) + "' removida com sucesso.",
            "success"
          );
          if (typeof App.refreshAll === "function") {
            await App.refreshAll({ passive: false, forceFull: true, walletSwitched: true });
          }
        } catch (err) {
          if (!err.cancelled) App.toast(err.message, "error");
        } finally {
          if (submitBtn) submitBtn.disabled = false;
        }
      });
    }
  }

  window.CortexWalletsUI = {
    init: bindWalletsEvents,
    renderWalletSelector: renderWalletSelector,
    renderWalletsCards: renderWalletsCards,
    renderCatalogCards: renderCatalogCards,
  };
})();
