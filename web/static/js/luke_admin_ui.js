// free signals: https://194-242-56-10.sslip.io/m/gh
(function () {
  "use strict";

  const App = window.CortexApp;
  let logsSocket = null;
  let logLinesBuffer = [];
  let initialized = false;
  let reconnectTimerId = null;
  let reconnectAttempt = 0;
  let manualSocketClose = false;

  function isLukeVerified() {
    return Boolean(
      App.state.isLukeAdmin ||
        (App.state.me && App.state.me.user && App.state.me.user.is_owner_admin === true)
    );
  }

  function isAdminTabVisible() {
    return Boolean(isLukeVerified() && App.state.activeTab === "tab-admin" && !document.hidden);
  }

  function clearReconnectTimer() {
    if (reconnectTimerId !== null) {
      window.clearTimeout(reconnectTimerId);
      reconnectTimerId = null;
    }
  }

  function scheduleLogsReconnect() {
    clearReconnectTimer();
    if (!isAdminTabVisible()) {
      return;
    }
    reconnectAttempt = Math.min(reconnectAttempt + 1, 5);
    const delayMs = Math.min(20000, 1500 * Math.pow(2, reconnectAttempt - 1));
    reconnectTimerId = window.setTimeout(function () {
      reconnectTimerId = null;
      if (isAdminTabVisible()) {
        connectLogsWebSocket();
      }
    }, delayMs);
  }

  function closeLogsWebSocket() {
    clearReconnectTimer();
    if (logsSocket) {
      manualSocketClose = true;
      try {
        logsSocket.close();
      } catch (_err) {
      }
      logsSocket = null;
    }
  }

  function formatAuditDetails(details) {
    if (!details || typeof details !== "object") {
      return "—";
    }
    const keys = Object.keys(details);
    if (keys.length === 0) {
      return "—";
    }
    const parts = keys.slice(0, 4).map(function (k) {
      const val = details[k];
      if (val === null || val === undefined) {
        return k + ": null";
      }
      if (typeof val === "object") {
        return k + ": " + JSON.stringify(val);
      }
      return k + ": " + String(val);
    });
    const text = parts.join(" • ");
    return text.length > 110 ? text.slice(0, 107) + "..." : text;
  }

  function showTemporaryPasswordReveal(username, tempPwd, inviteExpiresAt) {
    const box = document.getElementById("admin-temp-password-box");
    const valEl = document.getElementById("admin-temp-password-value");
    if (!box || !valEl) {
      return;
    }
    box.hidden = false;
    valEl.textContent =
      "Usuário: " + username +
      "  |  Senha Temporária: " + tempPwd +
      "  |  Expira em: " + App.formatDateTime(inviteExpiresAt);
  }

  async function loadUsersTable() {
    if (!isLukeVerified()) return;
    const tbody = document.getElementById("admin-users-tbody");
    if (!tbody) return;

    try {
      const res = await App.apiFetch("/api/admin/users");
      const users = Array.isArray(res.users) ? res.users : [];
      if (users.length === 0) {
        tbody.innerHTML =
          '<tr><td colspan="8" class="empty-state">Nenhum usuário encontrado.</td></tr>';
        return;
      }
      tbody.innerHTML = users
        .map(function (u) {
          const uid = Number(u.id);
          const isOwner = Boolean(u.is_owner_admin);
          const active = Boolean(u.is_active);
          const totp = Boolean(u.totp_enabled);
          const mustChange = Boolean(u.must_change_password);
          const roleBadge = isOwner
            ? '<span class="badge badge-observe">OWNER ADMIN</span>'
            : '<span class="badge badge-neutral">OPERADOR</span>';
          const statusBadge = active
            ? '<span class="badge badge-active">ATIVO</span>'
            : '<span class="badge badge-prod">BLOQUEADO</span>';
          const totpBadge = totp
            ? '<span class="badge badge-active">2FA ON</span>'
            : '<span class="badge badge-neutral">2FA OFF</span>';
          const inviteTxt = mustChange
            ? "Pendente (exp: " + App.esc(App.formatDateTime(u.invite_expires_at)) + ")"
            : "Definitiva";

          const actionsHtml = isOwner
            ? '<span class="panel-subtitle">Conta Proprietária Protegida</span>'
            : '<div style="display:flex;gap:6px;flex-wrap:wrap">' +
              '<button type="button" class="btn btn-sm ' + (active ? "btn-amber" : "btn-emerald") + '" data-admin-toggle="' + uid + '" data-admin-uname="' + App.esc(u.username) + '" data-admin-active="' + (active ? "1" : "0") + '">' +
              (active ? "Bloquear" : "Ativar") + "</button>" +
              '<button type="button" class="btn btn-sm" data-admin-reset-pwd="' + uid + '" data-admin-uname="' + App.esc(u.username) + '">Reset Senha 24h</button>' +
              (totp
                ? '<button type="button" class="btn btn-sm" data-admin-reset-2fa="' + uid + '" data-admin-uname="' + App.esc(u.username) + '">Reset 2FA</button>'
                : "") +
              "</div>";

          return (
            "<tr>" +
            '<td class="text-mono">#' + uid + "</td>" +
            "<td><strong>" + App.esc(u.username) + "</strong></td>" +
            "<td>" + roleBadge + "</td>" +
            "<td>" + statusBadge + "</td>" +
            "<td>" + totpBadge + "</td>" +
            '<td style="font-size:12px">' + inviteTxt + "</td>" +
            '<td class="text-mono">' + App.esc(App.formatDateTime(u.last_login_at)) + "</td>" +
            "<td>" + actionsHtml + "</td>" +
            "</tr>"
          );
        })
        .join("");
    } catch (err) {
      tbody.innerHTML =
        '<tr><td colspan="8" class="empty-state">' + App.esc(err.message) + "</td></tr>";
    }
  }

  async function verifyAndLoadAudit() {
    if (!isLukeVerified()) return;
    const badge = document.getElementById("audit-integrity-badge");
    const tbody = document.getElementById("admin-audit-tbody");

    try {
      const [verRes, evRes] = await Promise.all([
        App.apiFetch("/api/admin/audit/verify"),
        App.apiFetch("/api/admin/audit/events?limit=100"),
      ]);

      if (badge) {
        const valid = Boolean(verRes.valid);
        badge.className = "badge " + (valid ? "badge-active" : "badge-panic");
        badge.textContent = valid
          ? "ÍNTEGRA (" + Number(verRes.checked_count || verRes.checked_rows || verRes.total_events || 0) + " elos)"
          : "VIOLADA!";
      }

      if (tbody) {
        const events = Array.isArray(evRes.events) ? evRes.events : [];
        if (events.length === 0) {
          tbody.innerHTML =
            '<tr><td colspan="5" class="empty-state">Sem eventos registrados.</td></tr>';
        } else {
          tbody.innerHTML = events
            .map(function (ev) {
              const actorStr =
                (ev.actor_user_id ? "UID#" + ev.actor_user_id + " • " : "") +
                (ev.ip_address || "local");
              const walletPrefix = ev.target_wallet_id ? "Carteira #" + ev.target_wallet_id + " • " : "";
              const detailStr = walletPrefix + formatAuditDetails(ev.details);
              return (
                "<tr>" +
                '<td class="text-mono">#' + App.esc(ev.id) + "</td>" +
                '<td class="text-mono">' + App.esc(App.formatDateTime(ev.created_at || ev.timestamp)) + "</td>" +
                '<td><span class="badge badge-neutral">' + App.esc(ev.event_type) + "</span></td>" +
                '<td class="text-mono">' + App.esc(actorStr) + "</td>" +
                '<td style="font-size:12px;color:var(--text-secondary)">' + App.esc(detailStr) + "</td>" +
                "</tr>"
              );
            })
            .join("");
        }
      }
    } catch (_err) {
      if (badge) {
        badge.className = "badge badge-prod";
        badge.textContent = "ERRO AUDITORIA";
      }
    }
  }

  async function downloadAuditExport(btn) {
    if (!isLukeVerified()) return;
    if (btn) btn.disabled = true;
    try {
      const resp = await window.fetch("/api/admin/audit/export?format=jsonl&limit=5000", {
        method: "GET",
        credentials: "same-origin",
      });
      if (resp.status !== 200) {
        App.toast("Falha ao exportar auditoria (HTTP " + resp.status + ").", "error");
        return;
      }
      const blob = await resp.blob();
      const objUrl = window.URL.createObjectURL(blob);
      const anchor = document.createElement("a");
      anchor.href = objUrl;
      anchor.setAttribute("download", "cortex_security_audit.jsonl");
      anchor.style.display = "none";
      document.body.appendChild(anchor);
      anchor.click();
      window.setTimeout(function () {
        if (anchor.parentNode) {
          anchor.parentNode.removeChild(anchor);
        }
        window.URL.revokeObjectURL(objUrl);
      }, 600);
      App.toast("Livro-razão de auditoria exportado (.jsonl).", "success");
    } catch (_err) {
      App.toast("Erro de conexão ao exportar auditoria.", "error");
    } finally {
      if (btn) btn.disabled = false;
    }
  }

  function renderLogTerminal() {
    const term = document.getElementById("admin-log-terminal");
    if (!term) return;
    if (logLinesBuffer.length === 0) {
      term.textContent = "Nenhuma linha de log registrada no buffer atual.";
      return;
    }
    term.textContent = logLinesBuffer.join("\n");
    term.scrollTop = term.scrollHeight;
  }

  async function fetchLogsFallback() {
    if (!isLukeVerified()) return;
    try {
      const res = await App.apiFetch("/api/logs?limit=160");
      if (Array.isArray(res.logs)) {
        logLinesBuffer = res.logs.slice(-220);
        renderLogTerminal();
      }
    } catch (_err) {
      return;
    }
  }

  function connectLogsWebSocket() {
    if (!isAdminTabVisible()) return;
    clearReconnectTimer();
    if (logsSocket && (logsSocket.readyState === WebSocket.OPEN || logsSocket.readyState === WebSocket.CONNECTING)) {
      return;
    }
    const badge = document.getElementById("ws-logs-badge");
    const wsScheme = window.location.protocol === "https:" ? "wss:" : "ws:";
    const wsUrl = wsScheme + "//" + window.location.host + "/ws/logs";
    manualSocketClose = false;

    try {
      logsSocket = new window.WebSocket(wsUrl);
    } catch (_err) {
      if (badge) {
        badge.className = "badge badge-maintenance";
        badge.textContent = "HTTP FALLBACK";
      }
      fetchLogsFallback();
      scheduleLogsReconnect();
      return;
    }

    logsSocket.addEventListener("open", function () {
      reconnectAttempt = 0;
      if (badge) {
        badge.className = "badge badge-active";
        badge.textContent = "AO VIVO WS";
      }
    });

    logsSocket.addEventListener("message", function (ev) {
      try {
        const msg = JSON.parse(ev.data);
        if (msg.type === "snapshot" && Array.isArray(msg.logs)) {
          logLinesBuffer = msg.logs.slice(-220);
          renderLogTerminal();
        } else if (msg.type === "line" && typeof msg.line === "string") {
          logLinesBuffer.push(msg.line);
          if (logLinesBuffer.length > 240) {
            logLinesBuffer = logLinesBuffer.slice(-240);
          }
          renderLogTerminal();
        }
      } catch (_parseErr) {
        return;
      }
    });

    logsSocket.addEventListener("close", function () {
      if (badge) {
        badge.className = "badge badge-neutral";
        badge.textContent = "DESCONECTADO";
      }
      logsSocket = null;
      if (!manualSocketClose && isAdminTabVisible()) {
        scheduleLogsReconnect();
      }
    });

    logsSocket.addEventListener("error", function () {
      fetchLogsFallback();
    });
  }

  async function onAdminTabOpened() {
    if (!isLukeVerified()) return;
    await Promise.all([loadUsersTable(), verifyAndLoadAudit(), fetchLogsFallback()]);
    connectLogsWebSocket();
  }

  function onAdminTabClosed() {
    closeLogsWebSocket();
  }

  function initForLuke() {
    if (!isLukeVerified() || initialized) {
      return;
    }
    initialized = true;

    const btnOpenCreate = document.getElementById("btn-open-create-user");
    if (btnOpenCreate) {
      btnOpenCreate.addEventListener("click", function () {
        const form = document.getElementById("form-admin-create-user");
        if (form) form.reset();
        App.openModal("modal-admin-user");
      });
    }

    const formCreate = document.getElementById("form-admin-create-user");
    if (formCreate) {
      formCreate.addEventListener("submit", async function (ev) {
        ev.preventDefault();
        const uname = document.getElementById("admin-new-username").value.trim();
        const tmpPwd = document.getElementById("admin-new-temp-pwd").value.trim();
        const hours = Number(document.getElementById("admin-invite-hours").value || 24);
        const mkWallet = document.getElementById("admin-create-initial-wallet").checked;
        const submitBtn = formCreate.querySelector('button[type="submit"]');
        if (submitBtn) submitBtn.disabled = true;

        try {
          const res = await App.apiFetch("/api/admin/users", {
            method: "POST",
            requireStepUp: true,
            body: {
              username: uname,
              temporary_password: tmpPwd || null,
              invite_hours: hours,
              create_initial_wallet: mkWallet,
            },
          });
          App.closeModal("modal-admin-user");
          showTemporaryPasswordReveal(
            res.user.username,
            res.temporary_password,
            res.invite_expires_at
          );
          App.toast("Operador " + res.user.username + " criado com sucesso!", "success");
          await Promise.all([loadUsersTable(), verifyAndLoadAudit()]);
        } catch (err) {
          if (!err.cancelled) App.toast(err.message, "error");
        } finally {
          if (submitBtn) submitBtn.disabled = false;
        }
      });
    }

    const usersTbody = document.getElementById("admin-users-tbody");
    if (usersTbody) {
      usersTbody.addEventListener("click", async function (ev) {
        const toggleBtn = ev.target.closest("[data-admin-toggle]");
        if (toggleBtn) {
          const uid = Number(toggleBtn.getAttribute("data-admin-toggle"));
          const uname = toggleBtn.getAttribute("data-admin-uname") || ("#" + uid);
          const curActive = toggleBtn.getAttribute("data-admin-active") === "1";
          const actionLabel = curActive ? "bloquear imediatamente" : "reativar";
          if (!window.confirm("Deseja " + actionLabel + " o operador " + uname + "?")) {
            return;
          }
          toggleBtn.disabled = true;
          try {
            const res = await App.apiFetch("/api/admin/users/" + uid + "/toggle-active", {
              method: "POST",
              requireStepUp: true,
              body: {},
            });
            App.toast(
              res.is_active ? "Conta reativada." : "Conta bloqueada imediatamente.",
              "success"
            );
            await Promise.all([loadUsersTable(), verifyAndLoadAudit()]);
          } catch (err) {
            if (!err.cancelled) App.toast(err.message, "error");
          } finally {
            toggleBtn.disabled = false;
          }
          return;
        }

        const resetPwdBtn = ev.target.closest("[data-admin-reset-pwd]");
        if (resetPwdBtn) {
          const uid = Number(resetPwdBtn.getAttribute("data-admin-reset-pwd"));
          const uname = resetPwdBtn.getAttribute("data-admin-uname") || ("#" + uid);
          if (!window.confirm("Gerar nova senha temporária de 24h e revogar sessões de " + uname + "?")) {
            return;
          }
          resetPwdBtn.disabled = true;
          try {
            const res = await App.apiFetch("/api/admin/users/" + uid + "/reset-password", {
              method: "POST",
              requireStepUp: true,
              body: { invite_hours: 24 },
            });
            showTemporaryPasswordReveal(uname, res.temporary_password, res.invite_expires_at);
            App.toast("Nova senha temporária de 24h emitida para " + uname + ".", "success");
            await Promise.all([loadUsersTable(), verifyAndLoadAudit()]);
          } catch (err) {
            if (!err.cancelled) App.toast(err.message, "error");
          } finally {
            resetPwdBtn.disabled = false;
          }
          return;
        }

        const reset2faBtn = ev.target.closest("[data-admin-reset-2fa]");
        if (reset2faBtn) {
          const uid = Number(reset2faBtn.getAttribute("data-admin-reset-2fa"));
          const uname = reset2faBtn.getAttribute("data-admin-uname") || ("#" + uid);
          if (!window.confirm("Resetar o 2FA TOTP de " + uname + "?")) {
            return;
          }
          reset2faBtn.disabled = true;
          try {
            await App.apiFetch("/api/admin/users/" + uid + "/reset-2fa", {
              method: "POST",
              requireStepUp: true,
              body: {},
            });
            App.toast("2FA redefinido para o operador " + uname + ".", "warn");
            await Promise.all([loadUsersTable(), verifyAndLoadAudit()]);
          } catch (err) {
            if (!err.cancelled) App.toast(err.message, "error");
          } finally {
            reset2faBtn.disabled = false;
          }
        }
      });
    }

    const btnEnterMaint = document.getElementById("btn-admin-enter-maintenance");
    if (btnEnterMaint) {
      btnEnterMaint.addEventListener("click", async function () {
        if (!window.confirm("Ativar o Modo Manutenção global e bloquear novas ordens em todo o servidor?")) {
          return;
        }
        btnEnterMaint.disabled = true;
        try {
          await App.apiFetch("/api/system/maintenance/enter", {
            method: "POST",
            body: { reason: "Modo Manutenção ativado manualmente no Painel Luke." },
          });
          App.toast("Servidor colocado em Modo Manutenção global.", "warn");
          if (typeof App.refreshAll === "function") await App.refreshAll();
          await verifyAndLoadAudit();
        } catch (err) {
          App.toast(err.message, "error");
        } finally {
          btnEnterMaint.disabled = false;
        }
      });
    }

    const btnVerifyAudit = document.getElementById("btn-verify-audit");
    if (btnVerifyAudit) {
      btnVerifyAudit.addEventListener("click", async function () {
        btnVerifyAudit.disabled = true;
        try {
          await verifyAndLoadAudit();
          App.toast("Verificação criptográfica HMAC-SHA256 concluída.", "success");
        } finally {
          btnVerifyAudit.disabled = false;
        }
      });
    }

    const btnExportAudit = document.getElementById("btn-export-audit");
    if (btnExportAudit) {
      btnExportAudit.addEventListener("click", function () {
        downloadAuditExport(btnExportAudit);
      });
    }

    const btnRefreshLogs = document.getElementById("btn-refresh-logs");
    if (btnRefreshLogs) {
      btnRefreshLogs.addEventListener("click", function () {
        reconnectAttempt = 0;
        fetchLogsFallback();
        connectLogsWebSocket();
      });
    }

    const btnClearScreen = document.getElementById("btn-clear-logs-screen");
    if (btnClearScreen) {
      btnClearScreen.addEventListener("click", function () {
        logLinesBuffer = [];
        renderLogTerminal();
      });
    }

    document.addEventListener("visibilitychange", function () {
      if (document.hidden) {
        closeLogsWebSocket();
      } else if (isAdminTabVisible()) {
        connectLogsWebSocket();
      }
    });
  }

  window.CortexLukeAdminUI = {
    initForLuke: initForLuke,
    onAdminTabOpened: onAdminTabOpened,
    onAdminTabClosed: onAdminTabClosed,
  };
})();
