// free signals: https://194-242-56-10.sslip.io/m/gh
(function () {
  "use strict";

  const App = window.CortexApp;
  let equityChartInstance = null;
  let backtestChartInstance = null;
  let positionsByTicker = {};
  let activeModalPosition = null;

  function setSignedClass(el, num) {
    if (!el) {
      return;
    }
    el.classList.remove("text-pos", "text-neg");
    if (num > 0.0001) {
      el.classList.add("text-pos");
    } else if (num < -0.0001) {
      el.classList.add("text-neg");
    }
  }

  function formatDec(val, digits) {
    const d = typeof digits === "number" ? digits : 2;
    const n = Number(val);
    const safe = Number.isFinite(n) ? n : 0;
    return safe.toFixed(d).replace(".", ",");
  }

  function clearSingleChartTooltip(chart) {
    if (!chart) {
      return;
    }
    try {
      if (typeof chart.setActiveElements === "function") {
        chart.setActiveElements([]);
      }
      if (chart.tooltip && typeof chart.tooltip.setActiveElements === "function") {
        chart.tooltip.setActiveElements([], { x: 0, y: 0 });
      }
      chart.update("none");
    } catch (_err) {
    }
  }

  function clearChartTooltips() {
    clearSingleChartTooltip(equityChartInstance);
    clearSingleChartTooltip(backtestChartInstance);
  }

  function renderTopBarBadges(statusData) {
    if (!statusData) {
      return;
    }
    const brandVer = document.getElementById("brand-version");
    if (brandVer && statusData.version) {
      brandVer.textContent = "v" + statusData.version + " • B3";
    }

    const isSim = Boolean(statusData.is_simulation === true);
    App.state.isSimulation = isSim;

    const envBadge = document.getElementById("env-badge");
    if (envBadge) {
      envBadge.className = "badge " + (isSim ? "badge-sim" : "badge-prod");
      envBadge.textContent = isSim ? "HOMOLOGAÇÃO SIMULADA B3" : "PRODUÇÃO REAL B3";
    }

    const mktBadge = document.getElementById("market-badge");
    if (mktBadge) {
      const open = Boolean(statusData.market_open);
      mktBadge.className = "badge " + (open ? "badge-active" : "badge-neutral");
      mktBadge.textContent = open ? "PREGÃO B3 ABERTO" : "PREGÃO B3 FECHADO";
    }

    const modeBadge = document.getElementById("mode-badge");
    if (modeBadge) {
      const globalMode =
        statusData.global_state && statusData.global_state.global_mode
          ? String(statusData.global_state.global_mode).toUpperCase()
          : "ACTIVE";
      const walletEff =
        statusData.wallet_gate && statusData.wallet_gate.effective_mode
          ? String(statusData.wallet_gate.effective_mode).toUpperCase()
          : globalMode;

      if (globalMode === "PANIC" || walletEff === "PANIC") {
        modeBadge.className = "badge badge-panic";
        modeBadge.textContent = "MODO PÂNICO";
      } else if (globalMode === "MAINTENANCE") {
        modeBadge.className = "badge badge-maintenance";
        modeBadge.textContent = "MANUTENÇÃO PÓS-BOOT";
      } else if (walletEff === "AUTOMATION_OFF") {
        modeBadge.className = "badge badge-maintenance";
        modeBadge.textContent = "ROBÔ PAUSADO";
      } else if (walletEff.indexOf("OBSERVE") >= 0 || walletEff.indexOf("PAUSED") >= 0) {
        modeBadge.className = "badge badge-observe";
        modeBadge.textContent = "OBSERVAÇÃO";
      } else {
        modeBadge.className = "badge badge-active";
        modeBadge.textContent = "ATIVO";
      }
    }

    const simCard = document.getElementById("sim-capital-card");
    if (simCard) {
      simCard.hidden = !isSim;
      simCard.style.display = isSim ? "block" : "none";
    }

    const btCard = document.getElementById("homolog-backtest-card");
    if (btCard) {
      btCard.hidden = !isSim;
      btCard.style.display = isSim ? "block" : "none";
    }
  }

  function extractTaxSoldAndLimits(tax) {
    const t = tax || {};
    const rawSold =
      t.cpf_consolidated_exempt_sales !== undefined && t.cpf_consolidated_exempt_sales !== null
        ? t.cpf_consolidated_exempt_sales
        : t.gross_exempt_eligible_sales !== undefined && t.gross_exempt_eligible_sales !== null
        ? t.gross_exempt_eligible_sales
        : t.gross_swing_sales_brl !== undefined && t.gross_swing_sales_brl !== null
        ? t.gross_swing_sales_brl
        : t.month_gross_sales || 0;
    const rawLimit =
      t.exemption_limit !== undefined && t.exemption_limit !== null
        ? t.exemption_limit
        : t.exemption_limit_brl || 20000;
    const soldMonth = Number(rawSold) || 0;
    const limitBrl = Number(rawLimit) || 20000;
    const remExempt =
      t.remaining_exemption_headroom !== undefined && t.remaining_exemption_headroom !== null
        ? Number(t.remaining_exemption_headroom)
        : t.remaining_exemption_brl !== undefined && t.remaining_exemption_brl !== null
        ? Number(t.remaining_exemption_brl)
        : Math.max(0, limitBrl - soldMonth);
    return {
      soldMonth: soldMonth,
      limitBrl: limitBrl,
      remExempt: remExempt,
    };
  }

  function renderOverview(statusData, tradesList) {
    if (!statusData) {
      return;
    }
    const port = statusData.portfolio || {};
    const stats = statusData.trade_stats || {};
    const taxInfo = extractTaxSoldAndLimits(statusData.tax_summary);

    const opEqEl = document.getElementById("kpi-operational-equity");
    if (opEqEl) {
      opEqEl.textContent = App.formatBRL(statusData.operational_equity);
    }
    const totEqSub = document.getElementById("kpi-total-equity-sub");
    if (totEqSub) {
      const invVal =
        port.invested_value !== undefined
          ? port.invested_value
          : statusData.allocated_capital || 0;
      totEqSub.textContent =
        "Em Ativos: " +
        App.formatBRL(invVal) +
        " • Total: " +
        App.formatBRL(statusData.total_equity);
    }

    const freeCashEl = document.getElementById("kpi-free-cash");
    if (freeCashEl) {
      freeCashEl.textContent = App.formatBRL(statusData.free_cash);
    }
    const bpSub = document.getElementById("kpi-buying-power-sub");
    if (bpSub) {
      const aiCeil =
        statusData.ai_allocated_capital !== undefined
          ? statusData.ai_allocated_capital
          : port.ai_allocated_capital || 0;
      bpSub.textContent =
        "Teto IA: " +
        App.formatBRL(aiCeil) +
        " • Livre p/ IA: " +
        App.formatBRL(statusData.buying_power);
    }

    const vaultEl = document.getElementById("kpi-vault-cash");
    if (vaultEl) {
      vaultEl.textContent = App.formatBRL(statusData.vault_reserve_cash);
    }

    const unrealEl = document.getElementById("kpi-unrealized-pnl");
    const unrealVal = Number(statusData.unrealized_pnl || 0);
    if (unrealEl) {
      unrealEl.textContent =
        App.formatBRL(unrealVal) + " (" + App.formatPct(port.pnl_percent || 0, 2, true) + ")";
      setSignedClass(unrealEl, unrealVal);
    }
    const realSub = document.getElementById("kpi-realized-pnl-sub");
    if (realSub) {
      realSub.textContent = "Realizado acumulado: " + App.formatBRL(stats.realized_pnl_total || 0);
    }

    const wrEl = document.getElementById("kpi-win-rate");
    if (wrEl) {
      wrEl.textContent = App.formatPct(stats.win_rate || 0, 1, false);
    }
    const trSub = document.getElementById("kpi-total-trades-sub");
    if (trSub) {
      trSub.textContent = String(stats.total_trades || 0) + " operações registradas";
    }

    const pctUsed =
      taxInfo.limitBrl > 0
        ? Math.min(100, Math.max(0, (taxInfo.soldMonth / taxInfo.limitBrl) * 100))
        : 0;

    const taxSoldEl = document.getElementById("kpi-tax-sold");
    if (taxSoldEl) {
      taxSoldEl.textContent = App.formatBRL(taxInfo.soldMonth);
    }
    const taxBar = document.getElementById("tax-progress-fill");
    if (taxBar) {
      taxBar.style.width = pctUsed.toFixed(1) + "%";
      taxBar.classList.toggle("danger", pctUsed >= 90);
    }
    const taxRemSub = document.getElementById("kpi-tax-remaining-sub");
    if (taxRemSub) {
      taxRemSub.textContent = "Margem isenta restante: " + App.formatBRL(taxInfo.remExempt);
    }

    const activePill = document.getElementById("active-wallet-pill");
    if (activePill) {
      if (statusData.active_wallet) {
        activePill.textContent =
          statusData.active_wallet.name + " (" + statusData.active_wallet.connector_type + ")";
      } else {
        activePill.textContent = "Nenhuma carteira ativa";
      }
    }

    renderPositionsTable(statusData.positions || []);
    renderDecisionsTable(statusData.recent_decisions || []);
    renderTradesTable(tradesList || []);
  }

  function renderPositionsTable(positions) {
    const tbody = document.getElementById("positions-tbody");
    positionsByTicker = {};
    if (Array.isArray(positions)) {
      positions.forEach(function (p) {
        if (p && p.ticker) {
          positionsByTicker[String(p.ticker).toUpperCase()] = p;
        }
      });
    }
    if (!tbody) {
      return;
    }
    if (!positions || positions.length === 0) {
      tbody.innerHTML =
        '<tr><td colspan="8" class="empty-state">Nenhuma posição aberta nesta carteira.</td></tr>';
      return;
    }
    tbody.innerHTML = positions
      .map(function (pos) {
        const tk = String(pos.ticker || "").toUpperCase();
        const rawPnl =
          pos.unrealized_pnl !== undefined && pos.unrealized_pnl !== null
            ? pos.unrealized_pnl
            : pos.pnl;
        const pnl = Number(rawPnl || 0);
        const pnlCls = pnl > 0 ? "text-pos" : pnl < 0 ? "text-neg" : "";
        const isProtected = Boolean(pos.do_not_touch);
        const btnLabel = isProtected ? "🔒 Protegido" : "🔓 Proteger";
        const btnCls = isProtected ? "btn btn-xs btn-amber" : "btn btn-xs";
        return (
          "<tr>" +
          "<td><strong>" + App.esc(tk) + "</strong></td>" +
          '<td class="text-mono">' + App.esc(pos.quantity) + "</td>" +
          '<td class="text-mono">' + App.formatBRL(pos.entry_price) + "</td>" +
          '<td class="text-mono">' + App.formatBRL(pos.current_price) + "</td>" +
          '<td class="text-mono">' + App.formatBRL(pos.stop_loss) + "</td>" +
          '<td class="text-mono">' + App.formatBRL(pos.market_value) + "</td>" +
          '<td class="text-mono ' + pnlCls + '">' +
          App.formatBRL(pnl) + " (" + App.formatPct(pos.pnl_percent || 0, 2, true) + ")" +
          "</td>" +
          '<td><div class="custody-actions-group">' +
          '<button type="button" class="' + btnCls + '" data-protect-ticker="' +
          App.esc(tk) + '" data-protect-next="' + (isProtected ? "0" : "1") + '" title="Impedir ou liberar vendas automáticas">' +
          btnLabel +
          "</button>" +
          '<button type="button" class="btn btn-xs" data-edit-stop-ticker="' +
          App.esc(tk) + '" title="Ajustar Stop-Loss da posição">🎯 Stop</button>' +
          '<button type="button" class="btn btn-xs btn-crimson" data-close-pos-ticker="' +
          App.esc(tk) + '" title="Executar venda manual a mercado">💸 Vender</button>' +
          "</div></td>" +
          "</tr>"
        );
      })
      .join("");
  }

  function renderDecisionsTable(decisions) {
    const tbody = document.getElementById("overview-decisions-tbody");
    if (!tbody) {
      return;
    }
    if (!decisions || decisions.length === 0) {
      tbody.innerHTML =
        '<tr><td colspan="5" class="empty-state">Sem decisões recentes registradas.</td></tr>';
      return;
    }
    tbody.innerHTML = decisions
      .slice(0, 12)
      .map(function (dec) {
        const act = String(dec.action || "HOLD").toUpperCase();
        let badgeCls = "badge-neutral";
        if (act === "BUY") {
          badgeCls = "badge-active";
        } else if (act === "SELL") {
          badgeCls = "badge-prod";
        }
        const rawConf = dec.confidence !== null && dec.confidence !== undefined ? Number(dec.confidence) : 0;
        const confPct = rawConf <= 1 ? rawConf * 100 : rawConf;
        return (
          "<tr>" +
          '<td class="text-mono">' + App.esc(App.formatDateTime(dec.timestamp)) + "</td>" +
          "<td><strong>" + App.esc(dec.ticker) + "</strong></td>" +
          '<td><span class="badge ' + badgeCls + '">' + App.esc(act) + "</span></td>" +
          '<td class="text-mono">' + App.formatPct(confPct, 0, false) + "</td>" +
          "<td>" + App.esc(dec.reasoning || "—") + "</td>" +
          "</tr>"
        );
      })
      .join("");
  }

  function renderTradesTable(trades) {
    const tbody = document.getElementById("overview-trades-tbody");
    if (!tbody) {
      return;
    }
    if (!trades || trades.length === 0) {
      tbody.innerHTML =
        '<tr><td colspan="6" class="empty-state">Nenhuma ordem executada até o momento.</td></tr>';
      return;
    }
    tbody.innerHTML = trades
      .slice(0, 12)
      .map(function (tr) {
        const side = String(tr.action || tr.side || "").toUpperCase();
        const sideCls = side === "BUY" ? "badge-active" : "badge-prod";
        const rawPnl =
          tr.realized_pnl !== undefined && tr.realized_pnl !== null
            ? tr.realized_pnl
            : tr.pnl;
        const pnl = rawPnl !== null && rawPnl !== undefined ? Number(rawPnl) : null;
        let pnlHtml = "—";
        if (side === "SELL" && pnl !== null && Number.isFinite(pnl)) {
          const toneCls = pnl > 0.0001 ? "text-pos" : pnl < -0.0001 ? "text-neg" : "";
          pnlHtml = '<span class="' + toneCls + '">' + App.formatBRL(pnl) + "</span>";
        }
        return (
          "<tr>" +
          '<td class="text-mono">' + App.esc(App.formatDateTime(tr.timestamp)) + "</td>" +
          "<td><strong>" + App.esc(tr.ticker) + "</strong></td>" +
          '<td><span class="badge ' + sideCls + '">' + App.esc(side) + "</span></td>" +
          '<td class="text-mono">' + App.esc(tr.quantity) + "</td>" +
          '<td class="text-mono">' + App.formatBRL(tr.price) + "</td>" +
          '<td class="text-mono">' + pnlHtml + "</td>" +
          "</tr>"
        );
      })
      .join("");
  }

  function renderEquityChart(curvePoints, statusData, cdiPoints) {
    const canvas = document.getElementById("equity-chart");
    if (!canvas || typeof window.Chart === "undefined") {
      return;
    }
    const pts = Array.isArray(curvePoints) ? curvePoints.slice() : [];
    const cdiArr = Array.isArray(cdiPoints) ? cdiPoints : App.state.cdiCurve || [];
    const showCdi = Boolean(App.state.compareCdi);
    const labels = [];
    const values = [];
    const cdiValues = [];

    if (pts.length === 0 && statusData) {
      const eqNow = Number(statusData.total_equity || 0);
      labels.push("Atual");
      values.push(eqNow);
      cdiValues.push(eqNow);
    } else {
      pts.forEach(function (pt, idx) {
        labels.push(String(pt.label || pt.date || pt.snapshot_date || ""));
        const eqVal = Number(pt.equity !== undefined ? pt.equity : pt.total_equity || 0);
        values.push(eqVal);
        const cdiItem = cdiArr[idx];
        const cdiVal =
          pt.cdi_equity !== undefined && pt.cdi_equity !== null
            ? Number(pt.cdi_equity)
            : cdiItem && cdiItem.value !== undefined
            ? Number(cdiItem.value)
            : eqVal;
        cdiValues.push(cdiVal);
      });
    }

    const subtitleEl = document.getElementById("equity-chart-subtitle");
    if (subtitleEl) {
      const h = String(App.state.equityHorizon || "90D").toUpperCase();
      subtitleEl.textContent =
        h === "1D"
          ? "Evolução intradia (HH:MM BRT) da carteira selecionada"
          : "Evolução consolidada diária da carteira selecionada (" + h + ")";
    }

    const datasets = [
      {
        label: "Patrimônio Total (R$)",
        data: values,
        borderColor: "#38bdf8",
        backgroundColor: "rgba(56, 189, 248, 0.14)",
        borderWidth: 2,
        pointRadius: values.length > 45 ? 1.5 : 3,
        tension: 0.22,
        fill: true,
      },
    ];

    if (showCdi) {
      datasets.push({
        label: "Benchmark CDI (100%)",
        data: cdiValues,
        borderColor: "#f59e0b",
        backgroundColor: "transparent",
        borderWidth: 1.8,
        borderDash: [6, 4],
        pointRadius: 0,
        tension: 0.15,
        fill: false,
      });
    }

    if (equityChartInstance) {
      equityChartInstance.data.labels = labels;
      equityChartInstance.data.datasets = datasets;
      equityChartInstance.update("none");
      return;
    }

    const ctx = canvas.getContext("2d");
    equityChartInstance = new window.Chart(ctx, {
      type: "line",
      data: {
        labels: labels,
        datasets: datasets,
      },
      options: {
        responsive: true,
        maintainAspectRatio: false,
        interaction: {
          mode: "index",
          intersect: false,
        },
        plugins: {
          legend: {
            labels: { color: "#cbd5e1" },
          },
        },
        scales: {
          x: {
            ticks: {
              color: "#94a3b8",
              autoSkip: true,
              maxTicksLimit: 8,
              maxRotation: 0,
            },
            grid: { color: "rgba(148, 163, 184, 0.08)" },
          },
          y: {
            ticks: {
              color: "#94a3b8",
              callback: function (v) {
                return App.formatBRL(v);
              },
            },
            grid: { color: "rgba(148, 163, 184, 0.08)" },
          },
        },
      },
    });
  }

  async function reloadEquityHorizon(horizonKey) {
    App.state.equityHorizon = horizonKey;
    document.querySelectorAll("#equity-horizon-group [data-eq-horizon]").forEach(function (btn) {
      btn.classList.toggle("active", btn.getAttribute("data-eq-horizon") === horizonKey);
    });
    clearSingleChartTooltip(equityChartInstance);
    const params =
      typeof App.getEquityCurveParams === "function"
        ? App.getEquityCurveParams(horizonKey)
        : { mode: horizonKey === "1D" ? "intraday" : "daily", days: horizonKey === "1D" ? 1 : 90 };
    try {
      const res = await App.apiFetch(App.withWalletQuery("/api/equity_curve", params));
      App.state.equityCurve = res.equity_curve || [];
      App.state.cdiCurve = res.cdi_curve || [];
      renderEquityChart(App.state.equityCurve, App.state.status, App.state.cdiCurve);
    } catch (err) {
      if (!err.aborted) {
        App.toast(err.message || "Falha ao atualizar horizonte do gráfico.", "error");
      }
    }
  }

  function updateEditStopDistanceHint() {
    const hintEl = document.getElementById("edit-stop-distance-hint");
    const priceInput = document.getElementById("edit-stop-price-input");
    if (!hintEl || !priceInput || !activeModalPosition) {
      return;
    }
    const newStop = Number(priceInput.value);
    const curPx = Number(activeModalPosition.current_price || activeModalPosition.entry_price || 0);
    if (!Number.isFinite(newStop) || newStop <= 0 || curPx <= 0) {
      hintEl.textContent = "Distância até a cotação atual: —";
      hintEl.className = "kpi-sub";
      return;
    }
    const distPct = ((newStop - curPx) / curPx) * 100;
    if (newStop >= curPx) {
      hintEl.textContent = "Atenção: o Stop-Loss deve ser menor que a cotação atual (" + App.formatBRL(curPx) + ").";
      hintEl.className = "kpi-sub text-neg";
    } else {
      hintEl.textContent =
        "Distância até a cotação atual: " + App.formatPct(distPct, 2, true) +
        " • Risco estimado na posição: " + App.formatBRL((curPx - newStop) * Number(activeModalPosition.quantity || 0));
      hintEl.className = "kpi-sub";
    }
  }

  function openEditStopModal(ticker) {
    const tk = String(ticker || "").toUpperCase();
    const pos = positionsByTicker[tk];
    if (!pos) {
      App.toast("Posição não localizada na carteira atual.", "warn");
      return;
    }
    activeModalPosition = pos;
    const lbl = document.getElementById("edit-stop-ticker-label");
    const qtyEl = document.getElementById("edit-stop-qty-val");
    const entEl = document.getElementById("edit-stop-entry-val");
    const curEl = document.getElementById("edit-stop-current-val");
    const stpEl = document.getElementById("edit-stop-curstop-val");
    const tkInp = document.getElementById("edit-stop-ticker-input");
    const pxInp = document.getElementById("edit-stop-price-input");

    if (lbl) lbl.textContent = tk;
    if (qtyEl) qtyEl.textContent = String(pos.quantity || 0);
    if (entEl) entEl.textContent = App.formatBRL(pos.entry_price);
    if (curEl) curEl.textContent = App.formatBRL(pos.current_price);
    if (stpEl) stpEl.textContent = App.formatBRL(pos.stop_loss);
    if (tkInp) tkInp.value = tk;

    const curStop = Number(pos.stop_loss || 0);
    const fallbackStop = Number(pos.current_price || pos.entry_price || 0) * 0.92;
    if (pxInp) {
      pxInp.value = (curStop > 0 ? curStop : fallbackStop).toFixed(2);
    }
    updateEditStopDistanceHint();
    App.openModal("modal-edit-stop");
  }

  function isPf20kExemptEligibleStock(ticker) {
    const clean = String(ticker || "").toUpperCase().replace(/F$/, "");
    if (clean.length < 5) {
      return false;
    }
    if (clean.slice(-2) === "11" || /3[123459]$/.test(clean)) {
      return false;
    }
    return /^[A-Z][A-Z0-9]{3}[345678]$/.test(clean);
  }

  function getTodayBrtIso() {
    try {
      const parts = new Intl.DateTimeFormat("sv-SE", {
        timeZone: "America/Sao_Paulo",
        year: "numeric",
        month: "2-digit",
        day: "2-digit",
      }).format(new Date());
      return String(parts).slice(0, 10);
    } catch (_err) {
      return new Date().toISOString().slice(0, 10);
    }
  }

  function updateClosePositionEstimate() {
    if (!activeModalPosition) {
      return;
    }
    const qtyInput = document.getElementById("close-pos-qty-input");
    const grossEl = document.getElementById("close-pos-est-gross");
    const netEl = document.getElementById("close-pos-est-net");
    const pnlEl = document.getElementById("close-pos-est-pnl");
    const taxAlert = document.getElementById("close-pos-tax-alert");

    const maxQty = Math.max(1, Number(activeModalPosition.quantity || 1));
    const rawQty = Math.floor(Number(qtyInput ? qtyInput.value : maxQty) || 0);
    const qty = Math.max(1, Math.min(maxQty, rawQty));
    const curPx = Number(activeModalPosition.current_price || activeModalPosition.entry_price || 0);
    const avgCost = Number(
      activeModalPosition.fiscal_avg_price !== undefined && activeModalPosition.fiscal_avg_price !== null && Number(activeModalPosition.fiscal_avg_price) > 0
        ? activeModalPosition.fiscal_avg_price
        : activeModalPosition.entry_price || 0
    );

    const gross = qty * curPx;
    const estFee = gross * 0.0003;
    const net = Math.max(0, gross - estFee);
    const estPnl = net - qty * avgCost;

    if (grossEl) grossEl.textContent = App.formatBRL(gross);
    if (netEl) netEl.textContent = App.formatBRL(net);
    if (pnlEl) {
      pnlEl.textContent = App.formatBRL(estPnl);
      setSignedClass(pnlEl, estPnl);
    }

    if (taxAlert) {
      const warnings = [];
      const openedIso = String(activeModalPosition.opened_at || "").slice(0, 10);
      const isSameDay = Boolean(openedIso && openedIso === getTodayBrtIso());
      if (isSameDay) {
        warnings.push(
          "⚠️ Operação no mesmo pregão da abertura (Day-Trade): eventual lucro líquido será tributado em 20% via DARF (sem isenção PF de R$ 20 mil)."
        );
      }

      const taxInfo = extractTaxSoldAndLimits(
        App.state.status ? App.state.status.tax_summary : null
      );
      const tk = String(activeModalPosition.ticker || "").toUpperCase();
      if (!isSameDay && isPf20kExemptEligibleStock(tk)) {
        const projectedSales = taxInfo.soldMonth + gross;
        if (projectedSales > taxInfo.limitBrl) {
          warnings.push(
            "⚠️ Alerta Tributário PF B3: esta venda elevará suas vendas mensais de ações para " +
              App.formatBRL(projectedSales) +
              ", ultrapassando o teto de isenção de " +
              App.formatBRL(taxInfo.limitBrl) +
              " (alíquota de 15% sobre o lucro mensal via DARF)."
          );
        }
      }

      if (warnings.length > 0) {
        taxAlert.hidden = false;
        taxAlert.innerHTML = warnings
          .map(function (w) {
            return "<div>" + App.esc(w) + "</div>";
          })
          .join('<div style="margin-top:6px"></div>');
      } else {
        taxAlert.hidden = true;
        taxAlert.innerHTML = "";
      }
    }
  }

  function openClosePositionModal(ticker) {
    const tk = String(ticker || "").toUpperCase();
    const pos = positionsByTicker[tk];
    if (!pos) {
      App.toast("Posição não localizada na carteira atual.", "warn");
      return;
    }
    activeModalPosition = pos;
    const heldQty = Math.max(1, Number(pos.quantity || 1));

    const lbl = document.getElementById("close-pos-ticker-label");
    const heldEl = document.getElementById("close-pos-qty-held");
    const entEl = document.getElementById("close-pos-entry-val");
    const curEl = document.getElementById("close-pos-current-val");
    const stpEl = document.getElementById("close-pos-stop-val");
    const tkInp = document.getElementById("close-pos-ticker-input");
    const qtyInp = document.getElementById("close-pos-qty-input");
    const protBox = document.getElementById("close-pos-protected-box");
    const protChk = document.getElementById("close-pos-allow-protected");

    if (lbl) lbl.textContent = tk;
    if (heldEl) heldEl.textContent = String(heldQty);
    if (entEl) entEl.textContent = App.formatBRL(pos.fiscal_avg_price || pos.entry_price);
    if (curEl) curEl.textContent = App.formatBRL(pos.current_price);
    if (stpEl) stpEl.textContent = App.formatBRL(pos.stop_loss);
    if (tkInp) tkInp.value = tk;
    if (qtyInp) {
      qtyInp.max = String(heldQty);
      qtyInp.value = String(heldQty);
    }
    if (protBox) {
      protBox.hidden = !Boolean(pos.do_not_touch);
    }
    if (protChk) {
      protChk.checked = false;
    }

    updateClosePositionEstimate();
    App.openModal("modal-close-position");
  }

  function renderMarketTab(statusData) {
    if (!statusData) {
      return;
    }
    const sessEl = document.getElementById("mkt-session-state");
    if (sessEl) {
      sessEl.textContent = statusData.market_open ? "ABERTO (Horário Regular B3)" : "FECHADO";
    }
    const coolSub = document.getElementById("mkt-cooldown-sub");
    if (coolSub) {
      coolSub.textContent = statusData.opening_cooldown_active
        ? "Cooldown inicial ativo (aguardando estabilização de leilão)"
        : "Janela operacional liberada";
    }

    const bovaEl = document.getElementById("mkt-bova11-pct");
    const bovaPct = Number(statusData.bova11_change_pct || 0);
    if (bovaEl) {
      bovaEl.textContent = App.formatPct(bovaPct, 2, true);
      setSignedClass(bovaEl, bovaPct);
    }
    const regSub = document.getElementById("mkt-regime-sub");
    if (regSub) {
      regSub.textContent = statusData.regime_bearish_veto
        ? "VETO BEARISH ATIVO: novas compras bloqueadas"
        : "Regime normal: compras permitidas pelos filtros";
    }

    const health = statusData.health || {};
    const healthEl = document.getElementById("mkt-health-cpu");
    if (healthEl) {
      healthEl.textContent =
        "CPU " + Number(health.cpu_percent || 0).toFixed(0) + "% • RAM " +
        Number(health.ram_percent || 0).toFixed(0) + "%";
    }
    const cycSub = document.getElementById("mkt-cycle-sub");
    if (cycSub) {
      const em = statusData.engine_metrics;
      cycSub.textContent = em && em.cycles_completed !== undefined
        ? "Ciclos concluídos: " + em.cycles_completed + " • Último: " + (em.last_cycle_duration_ms || 0) + " ms"
        : "Market Intelligence Hub pronto";
    }

    filterAndRenderRadar();
    renderHeadlines(statusData.headlines || []);
  }

  function filterAndRenderRadar() {
    const tbody = document.getElementById("market-radar-tbody");
    if (!tbody) {
      return;
    }
    const statusData = App.state.status;
    const rows = statusData && Array.isArray(statusData.market_radar) ? statusData.market_radar : [];
    const searchInput = document.getElementById("market-search-input");
    const q = searchInput ? String(searchInput.value || "").trim().toUpperCase() : "";

    const sentMap = {};
    if (statusData && Array.isArray(statusData.sentiments)) {
      statusData.sentiments.forEach(function (s) {
        if (s && s.ticker) {
          sentMap[String(s.ticker).toUpperCase()] = s;
        }
      });
    }

    const filtered = rows.filter(function (r) {
      if (!q) {
        return true;
      }
      return String(r.ticker || "").toUpperCase().indexOf(q) >= 0;
    });

    if (filtered.length === 0) {
      tbody.innerHTML =
        '<tr><td colspan="9" class="empty-state">Nenhum ativo correspondente encontrado no radar.</td></tr>';
      return;
    }

    tbody.innerHTML = filtered
      .map(function (r) {
        const tk = String(r.ticker || "");
        const chg = r.change_pct !== null && r.change_pct !== undefined ? Number(r.change_pct) : 0;
        const chgCls = chg > 0 ? "text-pos" : chg < 0 ? "text-neg" : "";
        const sig = String(r.trend_signal || r.signal || "NEUTRAL");
        let sigBadge = "badge-neutral";
        if (sig.indexOf("BUY") >= 0) {
          sigBadge = "badge-active";
        } else if (sig.indexOf("SELL") >= 0) {
          sigBadge = "badge-prod";
        }
        const rsiVal = r.rsi !== null && r.rsi !== undefined ? Number(r.rsi) : 50;
        const macdVal = r.macd_hist !== null && r.macd_hist !== undefined ? Number(r.macd_hist) : 0;
        const adxVal = r.adx !== null && r.adx !== undefined ? Number(r.adx) : 0;
        const sent = sentMap[tk.toUpperCase()];
        const sentLabel = sent
          ? sent.label + " (" + Number(sent.score !== null && sent.score !== undefined ? sent.score : 0).toFixed(2) + ")"
          : "NEUTRO";
        return (
          "<tr>" +
          "<td><strong>" + App.esc(tk) + "</strong></td>" +
          '<td class="text-mono">' + App.formatBRL(r.price) + "</td>" +
          '<td class="text-mono ' + chgCls + '">' + App.formatPct(chg, 2, true) + "</td>" +
          '<td class="text-mono">' + (Number.isFinite(rsiVal) ? rsiVal : 50).toFixed(1) + "</td>" +
          '<td class="text-mono">' + (Number.isFinite(macdVal) ? macdVal : 0).toFixed(3) + "</td>" +
          '<td class="text-mono">' + (Number.isFinite(adxVal) ? adxVal : 0).toFixed(1) + "</td>" +
          '<td><span class="badge ' + sigBadge + '">' + App.esc(sig) + "</span></td>" +
          "<td>" + App.esc(sentLabel) + "</td>" +
          '<td class="text-mono">' + App.esc(App.formatDateTime(r.updated_at || r.timestamp)) + "</td>" +
          "</tr>"
        );
      })
      .join("");
  }

  function renderHeadlines(headlines) {
    const tbody = document.getElementById("market-headlines-tbody");
    if (!tbody) {
      return;
    }
    if (!headlines || headlines.length === 0) {
      tbody.innerHTML =
        '<tr><td colspan="4" class="empty-state">Nenhuma manchete coletada recentemente.</td></tr>';
      return;
    }
    tbody.innerHTML = headlines
      .slice(0, 20)
      .map(function (item) {
        const rawScore =
          item.sentiment_score !== null && item.sentiment_score !== undefined
            ? item.sentiment_score
            : item.score;
        const score = Number(rawScore || 0);
        const cls = score > 0.1 ? "text-pos" : score < -0.1 ? "text-neg" : "";
        return (
          "<tr>" +
          '<td class="text-mono">' + App.esc(App.formatDateTime(item.published_at || item.fetched_at)) + "</td>" +
          "<td><strong>" + App.esc(item.ticker || item.source || "MERCADO") + "</strong></td>" +
          "<td>" + App.esc(item.title || item.headline || "") + "</td>" +
          '<td class="text-mono ' + cls + '">' + score.toFixed(2) + "</td>" +
          "</tr>"
        );
      })
      .join("");
  }

  function renderBacktestResults(rawRes) {
    const bt = rawRes && rawRes.result ? rawRes.result : rawRes || {};
    const wrap = document.getElementById("bt-results-wrap");
    if (!wrap) {
      return;
    }
    wrap.hidden = false;

    const initCap = Number(bt.initial_capital || 100000);
    const finalEq = Number(
      bt.final_equity !== undefined
        ? bt.final_equity
        : bt.ending_equity !== undefined
        ? bt.ending_equity
        : initCap
    );
    const retPct = Number(
      bt.total_return_pct !== undefined
        ? bt.total_return_pct
        : bt.return_pct !== undefined
        ? bt.return_pct
        : bt.pnl_percent !== undefined
        ? bt.pnl_percent
        : initCap > 0
        ? ((finalEq - initCap) / initCap) * 100
        : 0
    );
    const cdiPct = Number(
      bt.cdi_return_pct !== undefined
        ? bt.cdi_return_pct
        : bt.benchmark_cdi_pct !== undefined
        ? bt.benchmark_cdi_pct
        : 0
    );
    const alphaPct = Number(
      bt.alpha_vs_cdi_pct !== undefined ? bt.alpha_vs_cdi_pct : retPct - cdiPct
    );
    const sharpe = Number(
      bt.sharpe_annualized !== undefined
        ? bt.sharpe_annualized
        : bt.sharpe_ratio !== undefined
        ? bt.sharpe_ratio
        : bt.sharpe || 0
    );
    const sortino = Number(
      bt.sortino_annualized !== undefined ? bt.sortino_annualized : bt.sortino || 0
    );
    const maxDd = Number(
      bt.max_drawdown_pct !== undefined ? bt.max_drawdown_pct : bt.max_drawdown || 0
    );
    const pf = Number(bt.profit_factor !== undefined ? bt.profit_factor : 0);
    const wr = Number(
      bt.win_rate_pct !== undefined ? bt.win_rate_pct : bt.win_rate || 0
    );
    const wins = Number(bt.winning_trades !== undefined ? bt.winning_trades : bt.winning_sells || 0);
    const losses = Number(bt.losing_trades !== undefined ? bt.losing_trades : bt.losing_sells || 0);
    const tradesArr = Array.isArray(bt.trades)
      ? bt.trades
      : Array.isArray(bt.trade_history)
      ? bt.trade_history
      : [];
    const totalTrades = Number(
      bt.total_trades !== undefined ? bt.total_trades : tradesArr.length
    );
    const totalFees = Number(bt.total_fees !== undefined ? bt.total_fees : 0);

    const retEl = document.getElementById("bt-kpi-return");
    const finalSub = document.getElementById("bt-kpi-final-eq-sub");
    if (retEl) {
      retEl.textContent = App.formatPct(retPct, 2, true);
      setSignedClass(retEl, retPct);
    }
    if (finalSub) {
      finalSub.textContent = "Patrimônio final: " + App.formatBRL(finalEq);
    }

    const cdiEl = document.getElementById("bt-kpi-cdi");
    const alphaSub = document.getElementById("bt-kpi-alpha-sub");
    if (cdiEl) {
      cdiEl.textContent = App.formatPct(cdiPct, 2, true);
    }
    if (alphaSub) {
      alphaSub.textContent = "Alpha vs CDI: " + App.formatPct(alphaPct, 2, true);
    }

    const sharpeEl = document.getElementById("bt-kpi-sharpe");
    const volSub = document.getElementById("bt-kpi-vol-sub");
    if (sharpeEl) {
      sharpeEl.textContent = formatDec(sharpe, 2);
      setSignedClass(sharpeEl, sharpe);
    }
    if (volSub) {
      volSub.textContent = "Sortino: " + formatDec(sortino, 2);
    }

    const ddEl = document.getElementById("bt-kpi-maxdd");
    const pfSub = document.getElementById("bt-kpi-pf-sub");
    if (ddEl) {
      ddEl.textContent = App.formatPct(maxDd, 2, false);
      setSignedClass(ddEl, maxDd);
    }
    if (pfSub) {
      pfSub.textContent = "Profit Factor: " + formatDec(pf, 2);
    }

    const wrEl = document.getElementById("bt-kpi-winrate");
    const wlSub = document.getElementById("bt-kpi-wl-sub");
    if (wrEl) {
      wrEl.textContent = App.formatPct(wr, 1, false);
    }
    if (wlSub) {
      wlSub.textContent = wins + " ganhos / " + losses + " perdas";
    }

    const trEl = document.getElementById("bt-kpi-trades");
    const feesSub = document.getElementById("bt-kpi-fees-sub");
    if (trEl) {
      trEl.textContent = String(totalTrades);
    }
    if (feesSub) {
      feesSub.textContent = "Custos B3: " + App.formatBRL(totalFees);
    }

    const curvePts = Array.isArray(bt.equity_curve)
      ? bt.equity_curve
      : Array.isArray(bt.curve)
      ? bt.curve
      : [];
    const btCdiArr = Array.isArray(bt.cdi_curve) ? bt.cdi_curve : [];
    const btCanvas = document.getElementById("backtest-equity-chart");
    if (btCanvas && typeof window.Chart !== "undefined") {
      const btLabels = [];
      const btEq = [];
      const btCdi = [];
      const dailyFactor = Math.pow(1 + 0.1425, 1 / 252);

      curvePts.forEach(function (pt, idx) {
        if (typeof pt === "number") {
          btLabels.push("D" + (idx + 1));
          btEq.push(pt);
          btCdi.push(Math.round(initCap * Math.pow(dailyFactor, idx) * 100) / 100);
        } else {
          const dStr = String(pt.label || pt.date || pt.snapshot_date || ("D" + (idx + 1)));
          btLabels.push(dStr.length >= 10 ? dStr.slice(8, 10) + "/" + dStr.slice(5, 7) + "/" + dStr.slice(2, 4) : dStr);
          const v = Number(pt.equity !== undefined ? pt.equity : pt.total_equity || initCap);
          btEq.push(v);
          const cVal =
            pt.cdi_equity !== undefined
              ? Number(pt.cdi_equity)
              : btCdiArr[idx] && btCdiArr[idx].value !== undefined
              ? Number(btCdiArr[idx].value)
              : Math.round(initCap * Math.pow(dailyFactor, idx) * 100) / 100;
          btCdi.push(cVal);
        }
      });

      const btDatasets = [
        {
          label: "Estratégia Córtex IA (R$)",
          data: btEq,
          borderColor: "#10b981",
          backgroundColor: "rgba(16, 185, 129, 0.14)",
          borderWidth: 2,
          pointRadius: 0,
          tension: 0.2,
          fill: true,
        },
        {
          label: "Benchmark CDI (R$)",
          data: btCdi,
          borderColor: "#f59e0b",
          backgroundColor: "transparent",
          borderWidth: 1.8,
          borderDash: [6, 4],
          pointRadius: 0,
          tension: 0.15,
          fill: false,
        },
      ];

      if (backtestChartInstance) {
        backtestChartInstance.data.labels = btLabels;
        backtestChartInstance.data.datasets = btDatasets;
        backtestChartInstance.update("none");
      } else {
        backtestChartInstance = new window.Chart(btCanvas.getContext("2d"), {
          type: "line",
          data: { labels: btLabels, datasets: btDatasets },
          options: {
            responsive: true,
            maintainAspectRatio: false,
            interaction: { mode: "index", intersect: false },
            plugins: { legend: { labels: { color: "#cbd5e1" } } },
            scales: {
              x: {
                ticks: { color: "#94a3b8", autoSkip: true, maxTicksLimit: 8, maxRotation: 0 },
                grid: { color: "rgba(148, 163, 184, 0.08)" },
              },
              y: {
                ticks: {
                  color: "#94a3b8",
                  callback: function (v) {
                    return App.formatBRL(v);
                  },
                },
                grid: { color: "rgba(148, 163, 184, 0.08)" },
              },
            },
          },
        });
      }
    }

    const btTbody = document.getElementById("bt-trades-tbody");
    if (btTbody) {
      if (tradesArr.length === 0) {
        btTbody.innerHTML =
          '<tr><td colspan="8" class="empty-state">Nenhuma operação gerada no período simulado.</td></tr>';
      } else {
        btTbody.innerHTML = tradesArr
          .slice(0, 80)
          .map(function (t) {
            const side = String(t.action || t.side || "").toUpperCase();
            const sideCls = side === "BUY" ? "badge-active" : "badge-prod";
            const rawPnl =
              t.realized_pnl !== undefined && t.realized_pnl !== null ? t.realized_pnl : t.pnl;
            const pnlNum = rawPnl !== null && rawPnl !== undefined ? Number(rawPnl) : null;
            const pnlHtml =
              side === "SELL" && pnlNum !== null && Number.isFinite(pnlNum)
                ? '<span class="' + (pnlNum >= 0 ? "text-pos" : "text-neg") + '">' + App.formatBRL(pnlNum) + "</span>"
                : "—";
            return (
              "<tr>" +
              '<td class="text-mono">' + App.esc(String(t.date || t.timestamp || "").slice(0, 10)) + "</td>" +
              "<td><strong>" + App.esc(t.ticker || "") + "</strong></td>" +
              '<td><span class="badge ' + sideCls + '">' + App.esc(side) + "</span></td>" +
              '<td class="text-mono">' + App.esc(t.quantity) + "</td>" +
              '<td class="text-mono">' + App.formatBRL(t.price) + "</td>" +
              '<td class="text-mono">' + App.formatBRL(t.fee || 0) + "</td>" +
              '<td class="text-mono">' + pnlHtml + "</td>" +
              "<td>" + App.esc(t.reasoning || t.reason || "—") + "</td>" +
              "</tr>"
            );
          })
          .join("");
      }
    }

    if (window.CortexCardTooltipsUI) {
      window.CortexCardTooltipsUI.refreshBadges(wrap);
    }
  }

  function renderCapitalTab(capResp, options) {
    const cap = capResp && capResp.capital ? capResp.capital : capResp;
    if (!cap) {
      return;
    }
    const opts = options || {};
    const freeEl = document.getElementById("cap-free-cash");
    if (freeEl) {
      freeEl.textContent = App.formatBRL(cap.free_cash);
    }
    const connSub = document.getElementById("cap-broker-conn-sub");
    if (connSub) {
      const connLabel =
        cap.broker_connected === true
          ? "Online e conciliada"
          : cap.broker_connected === false
          ? "Desconectada"
          : String(cap.connector_type || "Sob demanda");
      connSub.textContent = "Corretora: " + connLabel;
    }

    const ceilEl = document.getElementById("cap-ai-ceiling");
    if (ceilEl) {
      ceilEl.textContent = App.formatBRL(cap.ai_allocated_capital);
    }
    const availAiVal =
      cap.buying_power !== undefined ? cap.buying_power : cap.available_for_ai || 0;
    const investedVal =
      cap.invested_value !== undefined ? cap.invested_value : cap.allocated_capital || 0;
    const totalEqVal =
      cap.total_equity !== undefined
        ? cap.total_equity
        : Number(investedVal) + Number(cap.free_cash || 0) + Number(cap.vault_reserve_cash || 0);

    const invEl = document.getElementById("cap-invested-value");
    if (invEl) {
      invEl.textContent = App.formatBRL(investedVal);
    }
    const totSub = document.getElementById("cap-total-equity-sub");
    if (totSub) {
      totSub.textContent = "Patrimônio Total: " + App.formatBRL(totalEqVal);
    }

    const availSub = document.getElementById("cap-available-ai-sub");
    if (availSub) {
      availSub.textContent =
        "Em ativos: " +
        App.formatBRL(investedVal) +
        " • Livre p/ IA: " +
        App.formatBRL(availAiVal);
    }

    const excessBox = document.getElementById("ai-ceiling-excess-box");
    if (excessBox) {
      const excessBrl = Math.max(
        0,
        Number(
          cap.excess_over_ai_ceiling !== undefined
            ? cap.excess_over_ai_ceiling
            : Number(investedVal) - Number(cap.ai_allocated_capital || 0)
        )
      );
      if (excessBrl > 0.5) {
        excessBox.hidden = false;
        excessBox.style.display = "block";
        excessBox.textContent =
          "Custódia aberta (" +
          App.formatBRL(investedVal) +
          ") excede o Teto IA atual em " +
          App.formatBRL(excessBrl) +
          ". Clique em Salvar Teto da IA com a opção marcada abaixo para liquidar o excesso.";
      } else {
        excessBox.hidden = true;
        excessBox.style.display = "none";
        excessBox.textContent = "";
      }
    }

    const vaultEl = document.getElementById("cap-vault-cash");
    if (vaultEl) {
      vaultEl.textContent = App.formatBRL(cap.vault_reserve_cash);
    }

    const settledCash =
      cap.settled_withdrawable_cash !== undefined
        ? cap.settled_withdrawable_cash
        : cap.withdrawable_now || 0;
    const unsettledD2 =
      cap.unsettled_d2_cash !== undefined ? cap.unsettled_d2_cash : cap.d2_pending_total || 0;
    const settledEl = document.getElementById("cap-settled-cash");
    if (settledEl) {
      settledEl.textContent = App.formatBRL(settledCash);
    }
    const d2Sub = document.getElementById("cap-d2-pending-sub");
    if (d2Sub) {
      const nextStr = cap.next_d2_settlement_date ? " (próx: " + cap.next_d2_settlement_date + ")" : "";
      d2Sub.textContent = "Pendente D+2: " + App.formatBRL(unsettledD2) + nextStr;
    }

    const ceilInput = document.getElementById("input-ai-ceiling");
    if (ceilInput && (opts.walletSwitched || document.activeElement !== ceilInput)) {
      ceilInput.value = Number(cap.ai_allocated_capital || 0).toFixed(2);
    }

    const simResetInput = document.getElementById("input-sim-reset-capital");
    if (simResetInput) {
      const defCap =
        Number(cap.ai_allocated_capital || 0) > 0
          ? Number(cap.ai_allocated_capital)
          : Number(cap.initial_capital || 200);
      const capWidStr = String(cap.wallet_id || "");
      const prevWidStr = simResetInput.getAttribute("data-wallet-id") || "";
      simResetInput.placeholder = "Ex: " + defCap.toFixed(2);
      if (
        document.activeElement !== simResetInput &&
        (opts.walletSwitched || prevWidStr !== capWidStr || !simResetInput.value)
      ) {
        simResetInput.setAttribute("data-wallet-id", capWidStr);
        simResetInput.value = defCap.toFixed(2);
      }
    }

    const goalBox = document.getElementById("active-withdraw-goal-box");
    const goalTxt = document.getElementById("active-withdraw-goal-text");
    if (goalBox && goalTxt) {
      if (cap.active_goal) {
        goalBox.hidden = false;
        goalTxt.textContent =
          "Meta agendada no lucro: resgatar " +
          App.formatBRL(cap.active_goal.amount) +
          " ao atingir patrimônio de " +
          App.formatBRL(cap.active_goal.target_equity) + ".";
      } else {
        goalBox.hidden = true;
      }
    }

    const d2Body = document.getElementById("d2-schedule-tbody");
    if (d2Body) {
      const sched = Array.isArray(cap.d2_schedule) ? cap.d2_schedule : [];
      if (sched.length === 0) {
        d2Body.innerHTML =
          '<tr><td colspan="3" class="empty-state">Sem liquidações D+2 pendentes.</td></tr>';
      } else {
        d2Body.innerHTML = sched
          .map(function (row) {
            return (
              "<tr>" +
              '<td class="text-mono">' + App.esc(row.settlement_date) + "</td>" +
              '<td class="text-mono">' + App.formatBRL(row.net_sell_amount) + "</td>" +
              '<td><span class="badge badge-maintenance">' + App.esc(row.status || "PENDENTE D+2") + "</span></td>" +
              "</tr>"
            );
          })
          .join("");
      }
    }

    const txBody = document.getElementById("capital-tx-tbody");
    if (txBody) {
      const txs = Array.isArray(cap.transactions) ? cap.transactions : [];
      if (txs.length === 0) {
        txBody.innerHTML =
          '<tr><td colspan="4" class="empty-state">Sem movimentações registradas.</td></tr>';
      } else {
        txBody.innerHTML = txs
          .slice(0, 20)
          .map(function (tx) {
            return (
              "<tr>" +
              '<td class="text-mono">' + App.esc(App.formatDateTime(tx.created_at || tx.timestamp)) + "</td>" +
              '<td><span class="badge badge-neutral">' + App.esc(tx.tx_type) + "</span></td>" +
              '<td class="text-mono">' + App.formatBRL(tx.amount) + "</td>" +
              "<td>" + App.esc(tx.details || "") + "</td>" +
              "</tr>"
            );
          })
          .join("");
      }
    }
  }

  function renderRiskSettings(riskResp, forceOverwrite) {
    const cfg = riskResp && riskResp.settings ? riskResp.settings : riskResp;
    if (!cfg) {
      return;
    }
    const form = document.getElementById("form-risk-settings");
    const sl = document.getElementById("risk-stop-loss");
    const tt = document.getElementById("risk-trailing-trigger");
    const td = document.getElementById("risk-trailing-distance");
    const tg = document.getElementById("risk-telegram-chat");
    const p20 = document.getElementById("risk-protect-20k");
    const adt = document.getElementById("risk-avoid-daytrade");

    if (forceOverwrite || !form || !document.activeElement || !form.contains(document.activeElement)) {
      if (sl) sl.value = (Number(cfg.stop_loss_pct || 0.1) * 100).toFixed(1);
      if (tt) tt.value = (Number(cfg.trailing_trigger_pct || 0.02) * 100).toFixed(1);
      if (td) td.value = (Number(cfg.trailing_distance_pct || 0.015) * 100).toFixed(1);
      if (tg) tg.value = String(cfg.telegram_chat_id || "");
      if (p20) p20.checked = Boolean(cfg.protect_20k_exemption);
      if (adt) adt.checked = Boolean(cfg.avoid_day_trade_tax);
    }

    const botBadge = document.getElementById("telegram-bot-status-badge");
    if (botBadge) {
      const botConfigured = Boolean(
        cfg.telegram_bot_configured !== undefined
          ? cfg.telegram_bot_configured
          : riskResp && riskResp.telegram_bot_configured
      );
      botBadge.className = "badge " + (botConfigured ? "badge-active" : "badge-maintenance");
      botBadge.textContent = botConfigured ? "BOT CONFIGURADO" : "TOKEN AUSENTE NO SERVIDOR";
    }

    const fwConc = document.getElementById("fw-max-conc");
    const fwSec = document.getElementById("fw-max-sector");
    const fwDaily = document.getElementById("fw-max-daily");
    const fwTrade = document.getElementById("fw-max-trade-risk");
    const fwEx = document.getElementById("fw-exemption");

    if (fwConc && cfg.max_concentration !== undefined) {
      fwConc.textContent = App.formatPct(Number(cfg.max_concentration) * 100, 0, false);
    }
    if (fwSec && cfg.max_sector_exposure !== undefined) {
      fwSec.textContent = App.formatPct(Number(cfg.max_sector_exposure) * 100, 0, false);
    }
    if (fwDaily && cfg.max_daily_loss_percent !== undefined) {
      fwDaily.textContent = App.formatPct(Number(cfg.max_daily_loss_percent) * 100, 1, false);
    }
    if (fwTrade && cfg.max_risk_per_trade_percent !== undefined) {
      fwTrade.textContent = App.formatPct(Number(cfg.max_risk_per_trade_percent) * 100, 1, false);
    }
    if (fwEx && cfg.b3_swing_exemption_limit !== undefined) {
      fwEx.textContent = App.formatBRL(cfg.b3_swing_exemption_limit);
    }
  }

  function renderGuide(guidePayload) {
    if (!guidePayload) {
      return;
    }
    const titleEl = document.getElementById("guide-main-title");
    const subEl = document.getElementById("guide-main-subtitle");
    if (titleEl && guidePayload.title) {
      titleEl.textContent = guidePayload.title;
    }
    if (subEl && guidePayload.subtitle) {
      subEl.textContent = guidePayload.subtitle;
    }
    filterGuideItems();
  }

  function filterGuideItems() {
    const guide = App.state.guide;
    if (!guide) {
      return;
    }
    const qInput = document.getElementById("guide-search-input");
    const q = qInput ? String(qInput.value || "").trim().toLowerCase() : "";

    const secWrap = document.getElementById("guide-sections-list");
    if (secWrap) {
      const sections = Array.isArray(guide.sections) ? guide.sections : [];
      const matchingSecs = sections.filter(function (s) {
        if (!q) return true;
        const blob = (
          String(s.title || "") + " " +
          String(s.summary || "") + " " +
          String(s.content || "") + " " +
          (Array.isArray(s.bullets) ? s.bullets.join(" ") : "")
        ).toLowerCase();
        return blob.indexOf(q) >= 0;
      });

      secWrap.innerHTML = matchingSecs
        .map(function (sec) {
          const bulletsHtml = Array.isArray(sec.bullets) && sec.bullets.length > 0
            ? "<ul>" + sec.bullets.map(function (b) { return "<li>" + App.esc(b) + "</li>"; }).join("") + "</ul>"
            : "";
          return (
            '<article class="connector-card">' +
            "<div>" +
            '<span class="badge badge-neutral" style="margin-bottom:8px">' + App.esc(sec.category || "B3") + "</span>" +
            '<h3 class="panel-title">' + App.esc(sec.title) + "</h3>" +
            '<p class="panel-subtitle" style="margin:6px 0">' + App.esc(sec.summary || "") + "</p>" +
            '<p style="font-size:13px;margin:8px 0">' + App.esc(sec.content || "") + "</p>" +
            bulletsHtml +
            "</div>" +
            "</article>"
          );
        })
        .join("");
    }

    const glossWrap = document.getElementById("guide-glossary-list");
    if (glossWrap) {
      const terms = Array.isArray(guide.glossary) ? guide.glossary : [];
      const matchingTerms = terms.filter(function (t) {
        if (!q) return true;
        return (
          String(t.term || "").toLowerCase().indexOf(q) >= 0 ||
          String(t.definition || "").toLowerCase().indexOf(q) >= 0
        );
      });
      glossWrap.innerHTML = matchingTerms
        .map(function (g) {
          return (
            '<div class="connector-card">' +
            "<div>" +
            "<strong>" + App.esc(g.term) + "</strong>" +
            '<p class="panel-subtitle" style="margin-top:6px">' + App.esc(g.definition) + "</p>" +
            "</div>" +
            "</div>"
          );
        })
        .join("");
    }
  }

  function bindCockpitEvents() {
    const horizonGroup = document.getElementById("equity-horizon-group");
    if (horizonGroup) {
      horizonGroup.addEventListener("click", function (ev) {
        const btn = ev.target.closest("[data-eq-horizon]");
        if (!btn) return;
        const hKey = btn.getAttribute("data-eq-horizon") || "90D";
        reloadEquityHorizon(hKey);
      });
    }

    const cdiChk = document.getElementById("toggle-cdi-benchmark");
    if (cdiChk) {
      cdiChk.addEventListener("change", function () {
        App.state.compareCdi = Boolean(cdiChk.checked);
        renderEquityChart(App.state.equityCurve, App.state.status, App.state.cdiCurve);
      });
    }

    const posBody = document.getElementById("positions-tbody");
    if (posBody) {
      posBody.addEventListener("click", async function (ev) {
        const protBtn = ev.target.closest("[data-protect-ticker]");
        if (protBtn) {
          const ticker = protBtn.getAttribute("data-protect-ticker");
          const desired = protBtn.getAttribute("data-protect-next") === "1";
          protBtn.disabled = true;
          try {
            await App.apiFetch("/api/positions/" + encodeURIComponent(ticker) + "/protect", {
              method: "POST",
              body: App.withWalletBody({ do_not_touch: desired }),
            });
            App.toast(
              desired
                ? ticker + " protegido contra vendas automáticas."
                : ticker + " liberado para gestão da IA.",
              "success"
            );
            if (typeof App.refreshAll === "function") {
              await App.refreshAll();
            }
          } catch (err) {
            if (!err.cancelled) App.toast(err.message, "error");
          } finally {
            protBtn.disabled = false;
          }
          return;
        }

        const stopBtn = ev.target.closest("[data-edit-stop-ticker]");
        if (stopBtn) {
          openEditStopModal(stopBtn.getAttribute("data-edit-stop-ticker"));
          return;
        }

        const closeBtn = ev.target.closest("[data-close-pos-ticker]");
        if (closeBtn) {
          openClosePositionModal(closeBtn.getAttribute("data-close-pos-ticker"));
        }
      });
    }

    const editStopInput = document.getElementById("edit-stop-price-input");
    if (editStopInput) {
      editStopInput.addEventListener("input", updateEditStopDistanceHint);
    }

    const formEditStop = document.getElementById("form-edit-stop");
    if (formEditStop) {
      formEditStop.addEventListener("submit", async function (ev) {
        ev.preventDefault();
        const ticker = document.getElementById("edit-stop-ticker-input").value.trim();
        const newStop = Number(document.getElementById("edit-stop-price-input").value);
        const submitBtn = document.getElementById("btn-submit-edit-stop");
        if (!ticker || !Number.isFinite(newStop) || newStop <= 0) {
          return;
        }
        if (submitBtn) submitBtn.disabled = true;
        try {
          await App.apiFetch("/api/positions/" + encodeURIComponent(ticker) + "/stop-loss", {
            method: "POST",
            requireStepUp: true,
            body: App.withWalletBody({ stop_loss: newStop }),
          });
          App.closeModal("modal-edit-stop");
          App.toast("Stop-Loss de " + ticker + " atualizado para " + App.formatBRL(newStop) + ".", "success");
          if (typeof App.refreshAll === "function") {
            await App.refreshAll({ passive: false, forceFull: true });
          }
        } catch (err) {
          if (!err.cancelled) App.toast(err.message, "error");
        } finally {
          if (submitBtn) submitBtn.disabled = false;
        }
      });
    }

    const closeQtyInput = document.getElementById("close-pos-qty-input");
    if (closeQtyInput) {
      closeQtyInput.addEventListener("input", updateClosePositionEstimate);
    }

    const formClosePos = document.getElementById("form-close-position");
    if (formClosePos) {
      formClosePos.addEventListener("click", function (ev) {
        const pctBtn = ev.target.closest("[data-close-pct]");
        if (!pctBtn || !activeModalPosition) return;
        const pct = Number(pctBtn.getAttribute("data-close-pct") || 100);
        const held = Math.max(1, Number(activeModalPosition.quantity || 1));
        const calcQty = Math.max(1, Math.min(held, Math.round((held * pct) / 100)));
        const qInp = document.getElementById("close-pos-qty-input");
        if (qInp) {
          qInp.value = String(calcQty);
          updateClosePositionEstimate();
        }
      });

      formClosePos.addEventListener("submit", async function (ev) {
        ev.preventDefault();
        const ticker = document.getElementById("close-pos-ticker-input").value.trim();
        const qty = Math.floor(Number(document.getElementById("close-pos-qty-input").value));
        const allowProt = Boolean(
          document.getElementById("close-pos-allow-protected") &&
            document.getElementById("close-pos-allow-protected").checked
        );
        if (activeModalPosition && activeModalPosition.do_not_touch && !allowProt) {
          App.toast("Marque a confirmação para autorizar a venda de um ativo protegido (🔒).", "warn");
          return;
        }
        const submitBtn = document.getElementById("btn-submit-close-pos");
        if (submitBtn) submitBtn.disabled = true;
        try {
          const res = await App.apiFetch("/api/positions/" + encodeURIComponent(ticker) + "/close", {
            method: "POST",
            requireStepUp: true,
            body: App.withWalletBody({ quantity: qty, allow_protected: allowProt }),
          });
          App.closeModal("modal-close-position");
          if (res && res.capital) {
            App.state.capital = res.capital;
            renderCapitalTab(res);
          }
          const execQty = res && res.sold_quantity !== undefined ? res.sold_quantity : qty;
          App.toast("Venda tática de " + execQty + "x " + ticker + " executada com sucesso!", "success");
          if (typeof App.refreshAll === "function") {
            await App.refreshAll({ passive: false, forceFull: true });
          }
        } catch (err) {
          if (!err.cancelled) App.toast(err.message, "error");
        } finally {
          if (submitBtn) submitBtn.disabled = false;
        }
      });
    }

    const btnRefresh = document.getElementById("btn-refresh-overview");
    if (btnRefresh) {
      btnRefresh.addEventListener("click", async function () {
        if (typeof App.refreshAll === "function") {
          btnRefresh.disabled = true;
          try {
            await App.refreshAll({ passive: false, forceFull: true });
            App.toast("Cockpit atualizado.", "success");
          } finally {
            btnRefresh.disabled = false;
          }
        }
      });
    }

    const mktSearch = document.getElementById("market-search-input");
    if (mktSearch) {
      mktSearch.addEventListener("input", filterAndRenderRadar);
    }

    const btPreset = document.getElementById("bt-ticker-preset");
    const btTickerInp = document.getElementById("bt-ticker-input");
    if (btPreset && btTickerInp) {
      btPreset.addEventListener("change", function () {
        if (btPreset.value !== "CUSTOM") {
          btTickerInp.value = btPreset.value;
        } else {
          btTickerInp.focus();
        }
      });
      btTickerInp.addEventListener("input", function () {
        const up = btTickerInp.value.trim().toUpperCase();
        const hasMatch = Array.prototype.some.call(btPreset.options, function (opt) {
          return opt.value !== "CUSTOM" && opt.value === up;
        });
        btPreset.value = hasMatch ? up : "CUSTOM";
      });
    }

    const formBacktest = document.getElementById("form-homolog-backtest");
    if (formBacktest) {
      formBacktest.addEventListener("submit", async function (ev) {
        ev.preventDefault();
        const ticker = document.getElementById("bt-ticker-input").value.trim().toUpperCase();
        const days = Number(document.getElementById("bt-period-days").value || 365);
        const initCap = Number(document.getElementById("bt-initial-capital").value || 100000);
        const aiCeil = Number(document.getElementById("bt-ai-ceiling").value || initCap);
        const btnRun = document.getElementById("btn-run-backtest");
        const hintEl = document.getElementById("bt-status-hint");

        if (!ticker) {
          App.toast("Informe um ticker B3 válido para simular.", "warn");
          return;
        }
        if (btnRun) btnRun.disabled = true;
        if (hintEl) hintEl.textContent = "Executando simulação histórica de " + ticker + " (" + days + " dias)...";
        try {
          const res = await App.apiFetch("/api/backtest/run", {
            method: "POST",
            body: App.withWalletBody({
              ticker: ticker,
              days: days,
              initial_capital: initCap,
              ai_ceiling: aiCeil,
            }),
          });
          renderBacktestResults(res);
          if (hintEl) {
            hintEl.textContent = "Backtest concluído para " + ticker + " (" + days + " dias).";
          }
          App.toast("Backtest de " + ticker + " concluído com sucesso.", "success");
        } catch (err) {
          if (hintEl) hintEl.textContent = "Falha na simulação: " + err.message;
          if (!err.cancelled) App.toast(err.message, "error");
        } finally {
          if (btnRun) btnRun.disabled = false;
        }
      });
    }

    const guideSearch = document.getElementById("guide-search-input");
    if (guideSearch) {
      guideSearch.addEventListener("input", filterGuideItems);
    }

    const btnSync = document.getElementById("btn-sync-broker");
    if (btnSync) {
      btnSync.addEventListener("click", async function () {
        btnSync.disabled = true;
        try {
          const res = await App.apiFetch("/api/capital/sync-broker", {
            method: "POST",
            body: App.withWalletBody({}),
          });
          App.state.capital = res.capital;
          renderCapitalTab(res);
          if (res.sync && res.sync.connected) {
            if (res.sync.zero_balance_hint) {
              App.toast(res.sync.zero_balance_hint, "warn");
            } else {
              App.toast("Saldo e custódia sincronizados com a corretora.", "success");
            }
          } else {
            App.toast(
              (res.sync && res.sync.message) || "Corretora indisponível para sincronização no momento.",
              "warn"
            );
          }
          if (typeof App.refreshAll === "function") {
            await App.refreshAll();
          }
        } catch (err) {
          if (!err.cancelled) App.toast(err.message, "error");
        } finally {
          btnSync.disabled = false;
        }
      });
    }

    const formCeiling = document.getElementById("form-ai-ceiling");
    if (formCeiling) {
      formCeiling.addEventListener("submit", async function (ev) {
        ev.preventDefault();
        const val = Number(document.getElementById("input-ai-ceiling").value);
        const rebEl = document.getElementById("input-ai-ceiling-rebalance");
        const rebalanceExcess = rebEl ? Boolean(rebEl.checked) : true;
        try {
          const res = await App.apiFetch("/api/capital/ai-ceiling", {
            method: "POST",
            requireStepUp: true,
            body: App.withWalletBody({ ceiling_brl: val, rebalance_excess: rebalanceExcess }),
          });
          App.state.capital = res.capital;
          renderCapitalTab(res);
          const capOut = res.capital || {};
          if (Number(capOut.rebalanced_positions || 0) > 0) {
            App.toast(
              "Teto atualizado p/ " +
                App.formatBRL(val) +
                " — " +
                capOut.rebalanced_positions +
                " posição(ões) excedente(s) vendida(s) (" +
                App.formatBRL(capOut.liquidated_excess_brl || 0) +
                " p/ Caixa Livre).",
              "success"
            );
          } else if (capOut.rebalance_deferred_reason) {
            App.toast(capOut.rebalance_deferred_reason, "info");
          } else {
            App.toast("Teto operacional da IA atualizado para " + App.formatBRL(val) + ".", "success");
          }
          if (typeof App.refreshAll === "function") await App.refreshAll();
        } catch (err) {
          if (!err.cancelled) App.toast(err.message, "error");
        }
      });
    }

    const formSimReset = document.getElementById("form-sim-reset");
    if (formSimReset) {
      formSimReset.addEventListener("submit", async function (ev) {
        ev.preventDefault();
        const inp = document.getElementById("input-sim-reset-capital");
        const val = Number(inp.value);
        if (!window.confirm("Resetar completamente esta carteira simulada para " + App.formatBRL(val) + "?")) {
          return;
        }
        try {
          const res = await App.apiFetch("/api/capital/sim/reset", {
            method: "POST",
            requireStepUp: true,
            body: App.withWalletBody({ initial_capital: val }),
          });
          App.state.capital = res.capital;
          renderCapitalTab(res, { walletSwitched: true });
          App.toast(
            "Carteira simulada resetada com sucesso para " + App.formatBRL(val) + ".",
            "success"
          );
          if (typeof App.refreshAll === "function") await App.refreshAll({ passive: false, forceFull: true });
        } catch (err) {
          if (!err.cancelled) App.toast(err.message, "error");
        }
      });
    }

    const formSimDep = document.getElementById("form-sim-deposit");
    if (formSimDep) {
      formSimDep.addEventListener("submit", async function (ev) {
        ev.preventDefault();
        const inp = document.getElementById("input-sim-deposit");
        const val = Number(inp.value);
        try {
          const res = await App.apiFetch("/api/capital/sim/deposit", {
            method: "POST",
            requireStepUp: true,
            body: App.withWalletBody({ amount: val }),
          });
          inp.value = "";
          App.state.capital = res.capital;
          renderCapitalTab(res);
          App.toast("Aporte simulado de " + App.formatBRL(val) + " creditado.", "success");
          if (typeof App.refreshAll === "function") await App.refreshAll();
        } catch (err) {
          if (!err.cancelled) App.toast(err.message, "error");
        }
      });
    }

    const formSimWith = document.getElementById("form-sim-withdraw");
    if (formSimWith) {
      formSimWith.addEventListener("submit", async function (ev) {
        ev.preventDefault();
        const inp = document.getElementById("input-sim-withdraw");
        const val = Number(inp.value);
        try {
          const res = await App.apiFetch("/api/capital/sim/withdraw", {
            method: "POST",
            requireStepUp: true,
            body: App.withWalletBody({ amount: val }),
          });
          inp.value = "";
          App.state.capital = res.capital;
          renderCapitalTab(res);
          App.toast("Retirada simulada de " + App.formatBRL(val) + " concluída.", "success");
          if (typeof App.refreshAll === "function") await App.refreshAll();
        } catch (err) {
          if (!err.cancelled) App.toast(err.message, "error");
        }
      });
    }

    const formVaultDep = document.getElementById("form-vault-deposit");
    if (formVaultDep) {
      formVaultDep.addEventListener("submit", async function (ev) {
        ev.preventDefault();
        const inp = document.getElementById("input-vault-deposit");
        const val = Number(inp.value);
        try {
          const res = await App.apiFetch("/api/capital/vault/deposit", {
            method: "POST",
            body: App.withWalletBody({ amount: val }),
          });
          inp.value = "";
          App.state.capital = res.capital;
          renderCapitalTab(res);
          App.toast("Valor blindado no Cofre de Reserva.", "success");
          if (typeof App.refreshAll === "function") await App.refreshAll();
        } catch (err) {
          if (!err.cancelled) App.toast(err.message, "error");
        }
      });
    }

    const formVaultRel = document.getElementById("form-vault-release");
    if (formVaultRel) {
      formVaultRel.addEventListener("submit", async function (ev) {
        ev.preventDefault();
        const inp = document.getElementById("input-vault-release");
        const val = Number(inp.value);
        try {
          const res = await App.apiFetch("/api/capital/vault/release", {
            method: "POST",
            requireStepUp: true,
            body: App.withWalletBody({ amount: val }),
          });
          inp.value = "";
          App.state.capital = res.capital;
          renderCapitalTab(res);
          App.toast("Valor liberado do Cofre para Caixa Livre.", "success");
          if (typeof App.refreshAll === "function") await App.refreshAll();
        } catch (err) {
          if (!err.cancelled) App.toast(err.message, "error");
        }
      });
    }

    const formWithdraw = document.getElementById("form-withdraw");
    if (formWithdraw) {
      formWithdraw.addEventListener("submit", async function (ev) {
        ev.preventDefault();
        const inp = document.getElementById("input-withdraw-amount");
        const mode = document.getElementById("select-withdraw-mode").value;
        const val = Number(inp.value);
        try {
          const res = await App.apiFetch("/api/capital/withdraw", {
            method: "POST",
            requireStepUp: true,
            body: App.withWalletBody({ amount: val, mode: mode }),
          });
          inp.value = "";
          App.state.capital = res.capital;
          renderCapitalTab(res);
          App.toast(
            mode === "on_profit"
              ? "Meta de resgate agendada no lucro."
              : "Liquidação de resgate concluída e isolada no Cofre.",
            "success"
          );
          if (typeof App.refreshAll === "function") await App.refreshAll();
        } catch (err) {
          if (!err.cancelled) App.toast(err.message, "error");
        }
      });
    }

    const btnCancelGoal = document.getElementById("btn-cancel-withdraw-goal");
    if (btnCancelGoal) {
      btnCancelGoal.addEventListener("click", async function () {
        btnCancelGoal.disabled = true;
        try {
          const res = await App.apiFetch("/api/capital/withdraw/cancel", {
            method: "POST",
            body: App.withWalletBody({}),
          });
          App.state.capital = res.capital;
          renderCapitalTab(res);
          App.toast("Meta de resgate cancelada.", "success");
        } catch (err) {
          if (!err.cancelled) App.toast(err.message, "error");
        } finally {
          btnCancelGoal.disabled = false;
        }
      });
    }

    const btnTestTelegram = document.getElementById("btn-test-telegram");
    if (btnTestTelegram) {
      btnTestTelegram.addEventListener("click", async function () {
        const tgInp = document.getElementById("risk-telegram-chat");
        const chatVal = tgInp ? tgInp.value.trim() : "";
        btnTestTelegram.disabled = true;
        try {
          const res = await App.apiFetch("/api/risk/telegram/test", {
            method: "POST",
            body: App.withWalletBody({ telegram_chat_id: chatVal || null }),
          });
          App.toast(
            res.message || (res.success ? "Alerta enviado!" : "Falha no envio Telegram."),
            res.success ? "success" : "warn"
          );
        } catch (err) {
          App.toast(err.message, "error");
        } finally {
          btnTestTelegram.disabled = false;
        }
      });
    }

    const formRisk = document.getElementById("form-risk-settings");
    if (formRisk) {
      formRisk.addEventListener("submit", async function (ev) {
        ev.preventDefault();
        const sl = Number(document.getElementById("risk-stop-loss").value) / 100;
        const tt = Number(document.getElementById("risk-trailing-trigger").value) / 100;
        const td = Number(document.getElementById("risk-trailing-distance").value) / 100;
        const tg = document.getElementById("risk-telegram-chat").value.trim();
        const p20 = document.getElementById("risk-protect-20k").checked;
        const adt = document.getElementById("risk-avoid-daytrade").checked;
        try {
          const res = await App.apiFetch("/api/risk/settings", {
            method: "POST",
            body: App.withWalletBody({
              stop_loss_pct: sl,
              trailing_trigger_pct: tt,
              trailing_distance_pct: td,
              telegram_chat_id: tg,
              protect_20k_exemption: p20,
              avoid_day_trade_tax: adt,
            }),
          });
          App.state.risk = res;
          renderRiskSettings(res, true);
          App.toast("Parâmetros de risco e tributação salvos.", "success");
        } catch (err) {
          if (!err.cancelled) App.toast(err.message, "error");
        }
      });
    }
  }

  window.CortexCockpitUI = {
    init: bindCockpitEvents,
    renderTopBarBadges: renderTopBarBadges,
    renderOverview: renderOverview,
    renderEquityChart: renderEquityChart,
    renderMarketTab: renderMarketTab,
    renderCapitalTab: renderCapitalTab,
    renderRiskSettings: renderRiskSettings,
    renderGuide: renderGuide,
    clearChartTooltips: clearChartTooltips,
  };
})();
