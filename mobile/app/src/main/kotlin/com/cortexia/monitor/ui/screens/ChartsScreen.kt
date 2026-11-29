package com.cortexia.monitor.ui.screens

import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.rememberScrollState
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.FilterChip
import androidx.compose.material3.Text
import androidx.compose.material3.pulltorefresh.PullToRefreshBox
import androidx.compose.material3.pulltorefresh.PullToRefreshDefaults
import androidx.compose.material3.pulltorefresh.rememberPullToRefreshState
import androidx.compose.runtime.Composable
import androidx.compose.runtime.remember
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.cortexia.monitor.data.DailyReport
import com.cortexia.monitor.data.Snapshot
import com.cortexia.monitor.stats.Stats
import com.cortexia.monitor.ui.Fmt
import com.cortexia.monitor.ui.UiState
import com.cortexia.monitor.ui.components.BarChart
import com.cortexia.monitor.ui.components.DonutChart
import com.cortexia.monitor.ui.components.GroupedBarChart
import com.cortexia.monitor.ui.components.HorizontalBars
import com.cortexia.monitor.ui.components.KpiCard
import com.cortexia.monitor.ui.components.KpiGrid
import com.cortexia.monitor.ui.components.LineChart
import com.cortexia.monitor.ui.components.SectionCard
import com.cortexia.monitor.ui.components.StatRow
import com.cortexia.monitor.ui.components.safeRoundToInt
import com.cortexia.monitor.ui.theme.CortexColors
import kotlin.math.abs

private val PERIODS = listOf(7, 30, 90, 180, 365)

fun filterCurveWindow(reports: List<DailyReport>, chartDays: Int): List<DailyReport> {
    val deduped = Stats.deduplicateDaily(reports)
    val maxPoints = chartDays.coerceAtLeast(1)
    return if (deduped.size > maxPoints) deduped.takeLast(maxPoints) else deduped
}

fun buildAllocationSlices(snap: Snapshot): List<Pair<String, Double>> {
    val st = snap.status
    val positionSlices = st.positions
        .filter { it.marketValue.isFinite() && it.marketValue > 0.0 }
        .sortedByDescending { it.marketValue }
        .map { it.ticker to it.marketValue }
    val groupedPositions = if (positionSlices.size > 8) {
        positionSlices.take(7) + ("Outros ativos" to positionSlices.drop(7).sumOf { it.second })
    } else {
        positionSlices
    }
    val freeCash = st.effectiveFreeCash.takeIf { it.isFinite() && it > 0.0 } ?: 0.0
    val vaultCash = st.effectiveVaultCash.takeIf { it.isFinite() && it > 0.0 } ?: 0.0
    return buildList {
        addAll(groupedPositions)
        if (freeCash > 0.0) add("Caixa livre" to freeCash)
        if (vaultCash > 0.0) add("Cofre" to vaultCash)
    }
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun ChartsScreen(
    state: UiState,
    padding: PaddingValues,
    onDays: (Int) -> Unit,
    onRefresh: () -> Unit = {},
) {
    val snap = state.snapshot
    val curve = remember(snap, state.chartDays) {
        snap?.let { filterCurveWindow(it.equityCurve, state.chartDays) }.orEmpty()
    }
    val perf = remember(curve) { Stats.performance(curve) }
    val daily = remember(curve) { Stats.dailyReturns(curve) }
    val tradeStats = remember(snap) { snap?.let { Stats.trades(it.trades) } }
    val decStats = remember(snap) { snap?.let { Stats.decisions(it.decisions) } }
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
            item {
                Row(Modifier.horizontalScroll(rememberScrollState()), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    PERIODS.forEach { d ->
                        FilterChip(
                            selected = state.chartDays == d,
                            onClick = { onDays(d) },
                            label = { Text(if (d == 365) "1 ano" else "$d dias") },
                        )
                    }
                }
            }
            if (snap == null) {
                item { Text("Sem dados.", color = CortexColors.TextMuted) }
                return@LazyColumn
            }

            if (perf != null) {
                item {
                    KpiGrid(
                        listOf<@Composable (Modifier) -> Unit>(
                            { m -> KpiCard("Retorno no período", Fmt.pct(perf.periodReturnPct), m, valueColor = CortexColors.signed(perf.periodReturnPct), sub = "${perf.days} pregões") },
                            { m -> KpiCard("Drawdown máximo", Fmt.pct(perf.maxDrawdownPct), m, valueColor = CortexColors.signed(perf.maxDrawdownPct)) },
                            { m -> KpiCard("Dias positivos", Fmt.pct(perf.positiveDaysPct, signed = false), m) },
                            { m -> KpiCard("Sharpe (anualiz.)", Fmt.num(perf.sharpe), m, valueColor = CortexColors.signed(perf.sharpe)) },
                        )
                    )
                }
            }

            item {
                SectionCard("Curva de patrimônio", subtitle = "1 ponto consolidado por dia · toque ou arraste") {
                    LineChart(
                        values = curve.map { it.total_equity },
                        labels = curve.map { Fmt.dayShort(it.dayKey) },
                        yFormatter = { Fmt.brlCompact(it) },
                        tooltip = { i -> "${Fmt.dayShort(curve[i].dayKey)} · ${Fmt.brl(curve[i].total_equity)} · ${Fmt.pct(curve[i].pnl_percent)}" },
                    )
                }
            }

            item {
                SectionCard("Retorno diário (%)") {
                    BarChart(
                        values = daily.map { it.second },
                        labels = daily.map { Fmt.dayShort(it.first) },
                        yFormatter = { String.format(java.util.Locale.US, "%.1f%%", it) },
                        tooltip = { i -> "${Fmt.dayShort(daily[i].first)}: ${Fmt.pct(daily[i].second)}" },
                    )
                }
            }

            if (curve.size >= 2) {
                item {
                    val dd = remember(curve) {
                        var peak = curve.first().total_equity
                        var prevInit = curve.first().initial_capital
                        curve.map { r ->
                            if (prevInit > 0.0 && r.initial_capital > 0.0 && abs(r.initial_capital - prevInit) > 0.01) {
                                val adjPeak = peak + (r.initial_capital - prevInit)
                                peak = if (adjPeak > 0.0) maxOf(adjPeak, r.total_equity) else r.total_equity
                            }
                            prevInit = r.initial_capital
                            peak = maxOf(peak, r.total_equity)
                            if (peak > 0.0) (r.total_equity - peak) / peak * 100.0 else 0.0
                        }
                    }
                    SectionCard("Drawdown (%)", subtitle = "Queda em relação ao pico anterior") {
                        LineChart(
                            values = dd,
                            labels = curve.map { Fmt.dayShort(it.dayKey) },
                            color = CortexColors.Negative,
                            height = 160.dp,
                            yFormatter = { String.format(java.util.Locale.US, "%.1f%%", it) },
                            tooltip = { i -> "${Fmt.dayShort(curve[i].dayKey)}: ${Fmt.pct(dd[i])}" },
                            zeroLine = true,
                        )
                    }
                }
            }

            item {
                val slices = remember(snap) { buildAllocationSlices(snap) }
                SectionCard("Alocação da carteira", subtitle = "Investido + Caixa livre + Cofre") {
                    DonutChart(slices, valueFormatter = { Fmt.brl(it) })
                }
            }

            if (curve.isNotEmpty()) {
                item {
                    SectionCard("Operações por dia", subtitle = "Compras x vendas consolidadas por pregão") {
                        GroupedBarChart(
                            a = curve.map { it.buys_count.toDouble() },
                            b = curve.map { it.sells_count.toDouble() },
                            labels = curve.map { Fmt.dayShort(it.dayKey) },
                            nameA = "Compras", nameB = "Vendas",
                            height = 170.dp,
                        )
                    }
                }
            }

            if (perf != null) {
                item {
                    SectionCard("Estatísticas de desempenho") {
                        StatRow("Retorno acumulado (desde o início)", Fmt.pct(perf.cumulativeReturnPct), CortexColors.signed(perf.cumulativeReturnPct))
                        StatRow("Retorno médio diário", Fmt.pct(perf.avgDailyPct), CortexColors.signed(perf.avgDailyPct))
                        StatRow("Volatilidade diária", Fmt.pct(perf.volatilityPct, signed = false))
                        StatRow("Melhor dia (${Fmt.dayShort(perf.bestDayDate)})", Fmt.pct(perf.bestDayPct), CortexColors.signed(perf.bestDayPct))
                        StatRow("Pior dia (${Fmt.dayShort(perf.worstDayDate)})", Fmt.pct(perf.worstDayPct), CortexColors.signed(perf.worstDayPct))
                        StatRow("Compras no período", perf.totalBuys.toString())
                        StatRow("Vendas no período", perf.totalSells.toString())
                    }
                }
            }

            if (tradeStats != null) {
                item {
                    SectionCard("Estatísticas de operações", subtitle = "P&L realizado oficial do servidor (fallback FIFO · últimos 365 dias)") {
                        StatRow("Total de ordens", "${tradeStats.totalTrades} (${tradeStats.buys} C / ${tradeStats.sells} V)")
                        StatRow("Volume negociado", Fmt.brl(tradeStats.volume))
                        StatRow("Vendas encerradas", tradeStats.closedTrades.toString())
                        StatRow("Taxa de acerto", Fmt.pct(tradeStats.winRatePct, signed = false), if (tradeStats.winRatePct >= 50) CortexColors.Positive else CortexColors.Warning)
                        StatRow("Ganhos / Perdas", "${tradeStats.wins} / ${tradeStats.losses}")
                        StatRow("P&L realizado", Fmt.brl(tradeStats.realizedPnl), CortexColors.signed(tradeStats.realizedPnl))
                        if (tradeStats.totalFees > 0.0) {
                            StatRow("Taxas e emolumentos B3", Fmt.brl(tradeStats.totalFees))
                        }
                        StatRow("Ganho médio", Fmt.brl(tradeStats.avgWin), CortexColors.Positive)
                        StatRow("Perda média", Fmt.brl(tradeStats.avgLoss), CortexColors.Negative)
                        StatRow("Fator de lucro", Fmt.num(tradeStats.profitFactor))
                        StatRow("Melhor operação", Fmt.brl(tradeStats.bestTrade), CortexColors.signed(tradeStats.bestTrade))
                        StatRow("Pior operação", Fmt.brl(tradeStats.worstTrade), CortexColors.signed(tradeStats.worstTrade))
                    }
                }
                if (tradeStats.byTicker.isNotEmpty()) {
                    item {
                        val items = (tradeStats.byTicker.take(6) + tradeStats.byTicker.takeLast(4))
                            .distinctBy { it.ticker }
                            .sortedByDescending { it.pnl }
                            .map { it.ticker to it.pnl }
                        SectionCard("P&L realizado por ativo", subtitle = "Melhores e piores") {
                            HorizontalBars(items, valueFormatter = { Fmt.brl(it) })
                        }
                    }
                }
            }

            if (decStats != null && decStats.total > 0) {
                item {
                    SectionCard("Decisões da IA", subtitle = "Últimas ${decStats.total} decisões") {
                        KpiGrid(
                            listOf<@Composable (Modifier) -> Unit>(
                                { m -> KpiCard("Compra", decStats.buy.toString(), m, valueColor = CortexColors.Positive) },
                                { m -> KpiCard("Venda", decStats.sell.toString(), m, valueColor = CortexColors.Negative) },
                                { m -> KpiCard("Manter", decStats.hold.toString(), m) },
                                { m -> KpiCard("Confiança média", Fmt.pct(decStats.avgConfidencePct, signed = false), m, valueColor = CortexColors.Primary) },
                            )
                        )
                        Spacer(Modifier.height(10.dp))
                        DonutChart(
                            listOf("Compra" to decStats.buy.toDouble(), "Venda" to decStats.sell.toDouble(), "Manter" to decStats.hold.toDouble())
                                .filter { it.second > 0 },
                            valueFormatter = { "${it.safeRoundToInt()} decisões" },
                        )
                    }
                }
            }
            item {
                Text(
                    "Os dados de patrimônio são consolidados por dia de pregão (${state.chartDays} dias solicitados).",
                    fontSize = 11.sp, color = CortexColors.TextMuted, modifier = Modifier.fillMaxWidth().padding(4.dp),
                )
            }
        }
    }
}
