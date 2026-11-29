package com.cortexia.monitor.ui.screens

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.Text
import androidx.compose.material3.pulltorefresh.PullToRefreshBox
import androidx.compose.material3.pulltorefresh.PullToRefreshDefaults
import androidx.compose.material3.pulltorefresh.rememberPullToRefreshState
import androidx.compose.runtime.Composable
import androidx.compose.runtime.remember
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.cortexia.monitor.data.EngineHealthTelemetry
import com.cortexia.monitor.data.Position
import com.cortexia.monitor.data.Snapshot
import com.cortexia.monitor.data.TaxTelemetry
import com.cortexia.monitor.data.num
import com.cortexia.monitor.data.str
import com.cortexia.monitor.stats.Stats
import com.cortexia.monitor.ui.Fmt
import com.cortexia.monitor.ui.UiState
import com.cortexia.monitor.ui.components.Badge
import com.cortexia.monitor.ui.components.KpiCard
import com.cortexia.monitor.ui.components.KpiGrid
import com.cortexia.monitor.ui.components.LineChart
import com.cortexia.monitor.ui.components.SectionCard
import com.cortexia.monitor.ui.components.StatRow
import com.cortexia.monitor.ui.components.StatusDot
import com.cortexia.monitor.ui.components.safeRoundToInt
import com.cortexia.monitor.ui.theme.CortexColors
import kotlin.math.abs

@OptIn(ExperimentalLayoutApi::class)
@Composable
fun StatusHeader(state: UiState) {
    val snap = state.snapshot
    SectionCard(title = "Status do sistema") {
        Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            StatusDot(if (state.offline) CortexColors.Negative else CortexColors.Positive)
            Text(
                if (state.offline) "Servidor sem resposta" else "Conectado",
                fontSize = 13.sp, fontWeight = FontWeight.SemiBold,
            )
            Spacer(Modifier.weight(1f))
            Text("Atualizado ${Fmt.ago(state.lastUpdate)}", fontSize = 11.sp, color = CortexColors.TextMuted)
        }
        if (snap != null) {
            val st = snap.status
            Spacer(Modifier.height(8.dp))
            FlowRow(
                horizontalArrangement = Arrangement.spacedBy(6.dp),
                verticalArrangement = Arrangement.spacedBy(6.dp),
            ) {
                if (snap.isProduction) {
                    Badge("PRODUÇÃO :8000", CortexColors.Negative)
                } else {
                    Badge("HOMOLOGAÇÃO :9001", CortexColors.Warning)
                }
                val market = st.market_status.uppercase()
                Badge(
                    "B3 $market",
                    when (market) {
                        "ABERTO" -> CortexColors.Positive
                        "FECHADO" -> CortexColors.TextMuted
                        else -> CortexColors.Warning
                    },
                )
                when {
                    st.isPanic -> Badge("PANIC", CortexColors.Negative)
                    st.isMaintenance -> Badge("MAINTENANCE", CortexColors.Warning)
                    else -> {
                        val mode = st.effectiveMode
                        val modeColor = when (mode) {
                            "ACTIVE" -> CortexColors.Positive
                            "OBSERVE_ONLY" -> CortexColors.Primary
                            else -> CortexColors.Warning
                        }
                        Badge(mode, modeColor)
                    }
                }
                val brokerConn = snap.brokerConnected
                if (snap.isProduction || brokerConn != null) {
                    Badge(
                        when (brokerConn) {
                            true -> "MT5 ONLINE"
                            false -> "MT5 OFFLINE"
                            null -> "MT5 —"
                        },
                        when (brokerConn) {
                            true -> CortexColors.Positive
                            false -> CortexColors.Negative
                            null -> CortexColors.TextMuted
                        },
                    )
                }
                if (st.opening_cooldown_active) {
                    Badge("COOLDOWN ABERTURA", CortexColors.Warning)
                }
                if (st.regime_bearish_veto) {
                    Badge("VETO BEAR", CortexColors.Warning)
                }
            }
            val blockReason = st.statusBlockReason
            if ((st.isPanic || st.isMaintenance) && !blockReason.isNullOrBlank()) {
                Spacer(Modifier.height(6.dp))
                Text(
                    blockReason,
                    fontSize = 12.sp,
                    color = if (st.isPanic) CortexColors.Negative else CortexColors.Warning,
                )
            }
        }
        if (state.error != null) {
            Spacer(Modifier.height(6.dp))
            Text(
                state.error,
                fontSize = 12.sp,
                color = if (state.offline) CortexColors.Negative else CortexColors.Warning,
            )
        }
    }
}

fun todayResult(snap: Snapshot, today: String): Pair<Double, Double>? {
    val st = snap.status
    val deduped = Stats.deduplicateDaily(snap.equityCurve)
    val totalEq = st.effectiveTotalEquity
    val opEq = st.effectiveOperationalEquity
    val currentInitCap = snap.capital?.capital.num("initial_capital") ?: st.effectiveInitialCapital

    val prev = deduped
        .filter { it.dayKey < today && it.total_equity > 0.0 }
        .maxByOrNull { it.dayKey }

    if (prev != null && totalEq > 0.0 && totalEq.isFinite()) {
        val capDelta = if (
            prev.initial_capital > 0.0 &&
            currentInitCap > 0.0 &&
            abs(currentInitCap - prev.initial_capital) > 0.01
        ) {
            currentInitCap - prev.initial_capital
        } else {
            0.0
        }
        val adjPrev = prev.total_equity + capDelta
        if (adjPrev > 0.0) {
            val diff = totalEq - adjPrev
            val pct = diff / adjPrev * 100.0
            if (diff.isFinite() && pct.isFinite()) {
                return diff to pct
            }
        }
    }

    val serverDailyPct = st.daily_pnl_percent
        ?: st.portfolio.num("daily_pnl_percent")
        ?: deduped.lastOrNull { it.dayKey == today }?.daily_pnl_percent

    if (serverDailyPct != null && serverDailyPct.isFinite() && serverDailyPct > -99.999) {
        val refCurrent = if (totalEq > 0.0 && totalEq.isFinite()) totalEq else opEq
        if (refCurrent > 0.0 && refCurrent.isFinite()) {
            val base = refCurrent / (1.0 + serverDailyPct / 100.0)
            val diff = refCurrent - base
            if (diff.isFinite()) {
                return diff to serverDailyPct
            }
        }
    }
    return null
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun DashboardScreen(
    state: UiState,
    padding: PaddingValues,
    today: String,
    onRefresh: () -> Unit = {},
) {
    val snap = state.snapshot
    val curve = remember(snap) { snap?.let { Stats.deduplicateDaily(it.equityCurve) }.orEmpty() }
    val dayRes = remember(snap, today) { snap?.let { todayResult(it, today) } }
    val taxTelemetry = remember(snap, today) { snap?.let { it.status.parseTaxTelemetry(it.trades, today) } }
    val healthTelemetry = remember(snap) { snap?.status?.parseEngineHealthTelemetry() }
    val pullState = rememberPullToRefreshState()
    PullToRefreshBox(
        isRefreshing = state.loading,
        onRefresh = onRefresh,
        state = pullState,
        modifier = Modifier.fillMaxSize(),
        indicator = {
            PullToRefreshDefaults.Indicator(
                state = pullState,
                isRefreshing = state.loading,
                modifier = Modifier
                    .align(Alignment.TopCenter)
                    .padding(top = padding.calculateTopPadding()),
            )
        },
    ) {
        LazyColumn(
            Modifier.fillMaxSize(),
            contentPadding = PaddingValues(
                start = 12.dp, end = 12.dp,
                top = padding.calculateTopPadding() + 8.dp, bottom = padding.calculateBottomPadding() + 16.dp,
            ),
            verticalArrangement = Arrangement.spacedBy(10.dp),
        ) {
            item { StatusHeader(state) }
            if (snap == null) {
                item {
                    Text(
                        if (state.loading) "Carregando dados…" else "Sem dados. Arraste para baixo ou toque em atualizar.",
                        color = CortexColors.TextMuted, modifier = Modifier.padding(16.dp),
                    )
                }
                return@LazyColumn
            }
            val cap = snap.capital?.capital
            val st = snap.status
            val lastReport = curve.lastOrNull()
            val realizedPnl = cap.num("cumulative_realized_pnl")
                ?: st.portfolio.num("realized_pnl_total")
                ?: st.trade_stats.num("realized_pnl_total")
            val cumReturnPct = st.pnl_percent ?: st.portfolio.num("pnl_percent") ?: lastReport?.pnl_percent
            val buyingPower = st.effectiveBuyingPower ?: cap.num("buying_power")

            item {
                KpiGrid(
                    buildList<@Composable (Modifier) -> Unit> {
                        add { m -> KpiCard("Patrimônio total", Fmt.brl(st.effectiveTotalEquity), m) }
                        add { m -> KpiCard("Patrimônio operacional", Fmt.brl(st.effectiveOperationalEquity), m) }
                        add { m -> KpiCard("Caixa livre", Fmt.brl(st.effectiveFreeCash), m) }
                        add { m -> KpiCard("Cofre", Fmt.brl(st.effectiveVaultCash), m) }
                        add { m ->
                            KpiCard(
                                "Resultado hoje",
                                dayRes?.let { Fmt.brl(it.first) } ?: "—", m,
                                valueColor = CortexColors.signed(dayRes?.first ?: 0.0),
                                sub = dayRes?.let { Fmt.pct(it.second) },
                                subColor = CortexColors.signed(dayRes?.second ?: 0.0),
                            )
                        }
                        add { m ->
                            KpiCard(
                                "P&L não realizado", Fmt.brl(snap.unrealizedPnl), m,
                                valueColor = CortexColors.signed(snap.unrealizedPnl),
                                sub = "${st.positions.size} posição(ões)",
                            )
                        }
                        add { m ->
                            KpiCard(
                                "P&L realizado",
                                Fmt.brl(realizedPnl),
                                m,
                                valueColor = CortexColors.signed(realizedPnl ?: 0.0),
                            )
                        }
                        add { m ->
                            KpiCard(
                                "Retorno acumulado",
                                Fmt.pct(cumReturnPct),
                                m,
                                valueColor = CortexColors.signed(cumReturnPct ?: 0.0),
                                sub = lastReport?.let { "ref. ${Fmt.dayShort(it.dayKey)}" },
                            )
                        }
                        add { m ->
                            KpiCard(
                                "Investido em ativos",
                                Fmt.brl(cap.num("invested_value") ?: st.investedValue),
                                m,
                                sub = "Teto IA: ${Fmt.brl(st.effectiveAiCapital)}",
                            )
                        }
                        add { m -> KpiCard("Poder de compra", Fmt.brl(buyingPower), m) }
                        if (snap.isProduction) {
                            add { m ->
                                KpiCard(
                                    "D+2 a liquidar", Fmt.brl(cap.num("unsettled_d2_cash")), m,
                                    sub = cap.str("next_d2_settlement_date")?.let { "próx. ${Fmt.dayShort(it)}" },
                                )
                            }
                            add { m -> KpiCard("Sacável liquidado", Fmt.brl(cap.num("settled_withdrawable_cash")), m) }
                            add { m ->
                                val connected = snap.brokerConnected
                                KpiCard(
                                    "Corretora",
                                    when (connected) {
                                        true -> "Conectada"
                                        false -> "Desconectada"
                                        null -> "—"
                                    },
                                    m,
                                    valueColor = when (connected) {
                                        true -> CortexColors.Positive
                                        false -> CortexColors.Negative
                                        null -> CortexColors.TextMuted
                                    },
                                )
                            }
                        }
                    }
                )
            }

            if (taxTelemetry != null) {
                item { TaxThermometerCard(taxTelemetry) }
            }

            if (healthTelemetry != null) {
                item { EngineAndVpsHealthCard(healthTelemetry, st.regime_bearish_veto) }
            }

            if (curve.size >= 2) {
                item {
                    SectionCard("Evolução do patrimônio", subtitle = "Últimos ${curve.size} pregões consolidados") {
                        LineChart(
                            values = curve.map { it.total_equity },
                            labels = curve.map { Fmt.dayShort(it.dayKey) },
                            height = 150.dp,
                            yFormatter = { Fmt.brlCompact(it) },
                            tooltip = { i -> "${Fmt.dayShort(curve[i].dayKey)}: ${Fmt.brl(curve[i].total_equity)}" },
                        )
                    }
                }
            }
            item {
                SectionCard("Posições abertas", subtitle = "${st.positions.size} ativo(s)") {
                    if (st.positions.isEmpty()) Text("Nenhuma posição aberta.", color = CortexColors.TextMuted, fontSize = 13.sp)
                    st.positions.sortedBy { it.pnl_percent }.forEachIndexed { i, p ->
                        if (i > 0) HorizontalDivider(color = CortexColors.Outline, modifier = Modifier.padding(vertical = 8.dp))
                        PositionRow(p, state.config.stopProximityPct)
                    }
                }
            }
            if (st.recent_decisions.isNotEmpty()) {
                item {
                    SectionCard("Últimas decisões da IA") {
                        st.recent_decisions.take(6).forEach { d ->
                            val confPct = (d.confidence * 100.0).safeRoundToInt()
                            Row(Modifier.fillMaxWidth().padding(vertical = 4.dp), verticalAlignment = Alignment.CenterVertically) {
                                Badge(d.action.uppercase(), actionColor(d.action))
                                Spacer(Modifier.width(8.dp))
                                Text(d.ticker, fontWeight = FontWeight.SemiBold, fontSize = 13.sp, modifier = Modifier.weight(1f))
                                Text("$confPct%", fontSize = 12.sp, color = CortexColors.TextMuted)
                                Spacer(Modifier.width(8.dp))
                                Text(Fmt.dateTime(d.timestamp), fontSize = 11.sp, color = CortexColors.TextMuted)
                            }
                        }
                    }
                }
            }
        }
    }
}

@Composable
fun TaxThermometerCard(tax: TaxTelemetry) {
    val ratio = if (tax.monthlyLimit > 0.0) {
        (tax.monthlyEligibleSales / tax.monthlyLimit).toFloat().let { if (it.isFinite()) it.coerceIn(0f, 1f) else 0f }
    } else {
        0f
    }
    val barColor = when {
        tax.isLimitExceeded || tax.estimatedDarf > 0.0 -> CortexColors.Negative
        tax.usagePct >= 80.0 -> CortexColors.Warning
        else -> CortexColors.Positive
    }
    val statusBadgeText = when {
        tax.isLimitExceeded || tax.estimatedDarf > 0.0 -> "DARF ATIVO"
        tax.usagePct >= 80.0 -> "ATENÇÃO 80%"
        else -> "ISENTO PF"
    }
    val subLabel = buildString {
        append("Teto R$ 20.000/mês")
        if (!tax.referenceMonth.isNullOrBlank()) append(" · ${tax.referenceMonth}")
        if (!tax.isServerAuthoritative) append(" · estimado local")
    }
    SectionCard(
        title = "Termômetro Fiscal PF",
        subtitle = subLabel,
        trailing = { Badge(statusBadgeText, barColor) },
    ) {
        LinearProgressIndicator(
            progress = { ratio },
            modifier = Modifier
                .fillMaxWidth()
                .height(6.dp),
            color = barColor,
            trackColor = CortexColors.SurfaceHigh,
        )
        Spacer(Modifier.height(8.dp))
        StatRow(
            label = "Vendas elegíveis no mês (${Fmt.pct(tax.usagePct, signed = false)})",
            value = Fmt.brl(tax.monthlyEligibleSales),
        )
        StatRow(
            label = "Margem isenta restante",
            value = Fmt.brl(tax.remainingMargin),
            valueColor = if (tax.remainingMargin > 0.0) CortexColors.Positive else CortexColors.Warning,
        )
        StatRow(
            label = "DARF estimado",
            value = Fmt.brl(tax.estimatedDarf),
            valueColor = if (tax.estimatedDarf > 0.0) CortexColors.Negative else CortexColors.TextPrimary,
        )
    }
}

private fun resourceLoadColor(pct: Double?): Color = when {
    pct == null || !pct.isFinite() -> CortexColors.TextMuted
    pct >= 90.0 -> CortexColors.Negative
    pct >= 75.0 -> CortexColors.Warning
    else -> CortexColors.Positive
}

@Composable
fun EngineAndVpsHealthCard(health: EngineHealthTelemetry, bearishVeto: Boolean) {
    val badgeInfo = when (health.healthy) {
        true -> "SAUDÁVEL" to CortexColors.Positive
        false -> "DEGRADADO" to CortexColors.Warning
        null -> "TELEMETRIA" to CortexColors.Primary
    }
    SectionCard(
        title = "Saúde do Motor & VPS",
        subtitle = "Recursos do host, ciclo do motor e benchmark B3",
        trailing = { Badge(badgeInfo.first, badgeInfo.second) },
    ) {
        Row(
            modifier = Modifier.fillMaxWidth(),
            horizontalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            ResourceMeterTile("CPU", health.cpuPct, Modifier.weight(1f))
            ResourceMeterTile("RAM", health.ramPct, Modifier.weight(1f))
            ResourceMeterTile("Disco", health.diskPct, Modifier.weight(1f))
        }
        Spacer(Modifier.height(8.dp))
        StatRow(
            label = "Último ciclo do motor",
            value = Fmt.dateTime(health.lastCycleAt),
        )
        val bovaText = buildString {
            append(Fmt.pct(health.bova11ChangePct))
            if (bearishVeto) append(" · Veto Bear")
        }
        StatRow(
            label = "Variação BOVA11",
            value = bovaText,
            valueColor = CortexColors.signed(health.bova11ChangePct ?: 0.0),
        )
    }
}

@Composable
private fun ResourceMeterTile(label: String, pct: Double?, modifier: Modifier = Modifier) {
    val color = resourceLoadColor(pct)
    val progress = ((pct ?: 0.0) / 100.0).toFloat().let { if (it.isFinite()) it.coerceIn(0f, 1f) else 0f }
    Column(modifier) {
        Row(verticalAlignment = Alignment.CenterVertically) {
            Text(label, fontSize = 11.sp, color = CortexColors.TextMuted, modifier = Modifier.weight(1f))
            Text(
                Fmt.pct(pct, signed = false),
                fontSize = 12.sp,
                fontWeight = FontWeight.Bold,
                color = color,
            )
        }
        Spacer(Modifier.height(4.dp))
        LinearProgressIndicator(
            progress = { progress },
            modifier = Modifier
                .fillMaxWidth()
                .height(4.dp),
            color = color,
            trackColor = CortexColors.SurfaceHigh,
        )
    }
}

fun actionColor(action: String) = when (action.uppercase()) {
    "BUY" -> CortexColors.Positive
    "SELL" -> CortexColors.Negative
    else -> CortexColors.TextMuted
}

@Composable
fun PositionRow(p: Position, stopAlertPct: Double) {
    Column {
        Row(verticalAlignment = Alignment.CenterVertically) {
            Column(Modifier.weight(1f)) {
                Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                    Text(p.ticker, fontWeight = FontWeight.Bold, fontSize = 15.sp)
                    if (p.do_not_touch) {
                        Badge("PROTEGIDA", CortexColors.Primary)
                    }
                }
                Text(
                    "${p.quantity.toLong()} un · PM ${Fmt.brl(p.entry_price)} · Atual ${Fmt.brl(p.current_price)}",
                    fontSize = 11.sp, color = CortexColors.TextMuted,
                )
            }
            Column(horizontalAlignment = Alignment.End) {
                Text(Fmt.brl(p.pnl), color = CortexColors.signed(p.pnl), fontWeight = FontWeight.SemiBold, fontSize = 14.sp)
                Text(Fmt.pct(p.pnl_percent), color = CortexColors.signed(p.pnl_percent), fontSize = 12.sp)
            }
        }
        val dist = p.stopDistancePct
        if (dist != null) {
            Spacer(Modifier.height(6.dp))
            val danger = dist <= stopAlertPct
            Row(verticalAlignment = Alignment.CenterVertically) {
                Text(
                    "Stop ${Fmt.brl(p.stop_loss)} · ${Fmt.pct(dist, signed = false)} de margem",
                    fontSize = 11.sp, color = if (danger) CortexColors.Negative else CortexColors.TextMuted,
                    modifier = Modifier.weight(1f),
                )
            }
            val barProgress = (dist / 15.0).toFloat().let { if (it.isFinite()) it.coerceIn(0f, 1f) else 0f }
            LinearProgressIndicator(
                progress = { barProgress },
                modifier = Modifier.fillMaxWidth().padding(top = 4.dp).height(4.dp),
                color = if (danger) CortexColors.Negative else if (dist < stopAlertPct * 3) CortexColors.Warning else CortexColors.Positive,
                trackColor = CortexColors.SurfaceHigh,
            )
        }
    }
}
