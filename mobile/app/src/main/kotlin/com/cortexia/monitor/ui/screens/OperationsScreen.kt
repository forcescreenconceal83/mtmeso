package com.cortexia.monitor.ui.screens

import androidx.compose.animation.animateContentSize
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.FilterChip
import androidx.compose.material3.Text
import androidx.compose.material3.pulltorefresh.PullToRefreshBox
import androidx.compose.material3.pulltorefresh.PullToRefreshDefaults
import androidx.compose.material3.pulltorefresh.rememberPullToRefreshState
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.cortexia.monitor.data.Decision
import com.cortexia.monitor.data.Trade
import com.cortexia.monitor.stats.Stats
import com.cortexia.monitor.ui.Fmt
import com.cortexia.monitor.ui.UiState
import com.cortexia.monitor.ui.components.Badge
import com.cortexia.monitor.ui.components.SectionCard
import com.cortexia.monitor.ui.components.safeRoundToInt
import com.cortexia.monitor.ui.theme.CortexColors

private enum class OpsTab(val label: String) { TRADES("Ordens"), DECISIONS("Decisões"), LOGS("Logs") }

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun OperationsScreen(
    state: UiState,
    padding: PaddingValues,
    onRefresh: () -> Unit = {},
) {
    var tab by rememberSaveable { mutableStateOf(OpsTab.TRADES) }
    var onlyErrors by rememberSaveable { mutableStateOf(false) }
    var tickerFilter by rememberSaveable { mutableStateOf<String?>(null) }
    val snap = state.snapshot
    val visibleTabs = if (snap?.isOwnerAdmin == false) {
        listOf(OpsTab.TRADES, OpsTab.DECISIONS)
    } else {
        OpsTab.entries
    }
    val effectiveTab = if (tab in visibleTabs) tab else OpsTab.TRADES
    val allTrades = snap?.trades.orEmpty()
    val tickers = remember(allTrades) { allTrades.map { it.ticker }.distinct().sorted() }
    val filteredTrades = remember(allTrades, tickerFilter) {
        allTrades.filter { tickerFilter == null || it.ticker == tickerFilter }
    }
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
            verticalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            item {
                Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    visibleTabs.forEach { t ->
                        FilterChip(selected = effectiveTab == t, onClick = { tab = t }, label = { Text(t.label) })
                    }
                }
            }
            if (snap == null) {
                item { Text("Sem dados.", color = CortexColors.TextMuted) }
                return@LazyColumn
            }
            when (effectiveTab) {
                OpsTab.TRADES -> {
                    if (tickers.size > 1) {
                        item {
                            androidx.compose.foundation.lazy.LazyRow(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                                item { FilterChip(selected = tickerFilter == null, onClick = { tickerFilter = null }, label = { Text("Todos") }) }
                                items(tickers) { t ->
                                    FilterChip(selected = tickerFilter == t, onClick = { tickerFilter = t }, label = { Text(t) })
                                }
                            }
                        }
                    }
                    if (filteredTrades.isEmpty()) item { Text("Nenhuma ordem registrada.", color = CortexColors.TextMuted) }
                    items(filteredTrades, key = { it.id ?: it.hashCode().toLong() }) { trade ->
                        val isDayTrade = remember(trade, allTrades) { Stats.isDayTradeSell(trade, allTrades) }
                        TradeCard(trade, isDayTrade = isDayTrade)
                    }
                }
                OpsTab.DECISIONS -> {
                    if (snap.decisions.isEmpty()) item { Text("Nenhuma decisão registrada.", color = CortexColors.TextMuted) }
                    items(snap.decisions) { DecisionCard(it) }
                }
                OpsTab.LOGS -> {
                    if (!snap.isOwnerAdmin) {
                        item {
                            Text(
                                "Logs administrativos do motor são restritos à conta proprietária.",
                                color = CortexColors.TextMuted,
                                fontSize = 13.sp,
                            )
                        }
                    } else {
                        item {
                            FilterChip(selected = onlyErrors, onClick = { onlyErrors = !onlyErrors }, label = { Text("Somente WARNING/ERROR") })
                        }
                        val lines = snap.logs.reversed().filter {
                            !onlyErrors || it.contains("[ERROR]") || it.contains("[CRITICAL]") || it.contains("[WARNING]")
                        }
                        if (lines.isEmpty()) item { Text("Sem linhas de log.", color = CortexColors.TextMuted) }
                        items(lines) { line ->
                            val color = when {
                                line.contains("[ERROR]") || line.contains("[CRITICAL]") -> CortexColors.Negative
                                line.contains("[WARNING]") -> CortexColors.Warning
                                line.contains("[DEBUG]") -> CortexColors.TextMuted
                                else -> CortexColors.TextPrimary
                            }
                            Text(line, color = color, fontSize = 11.sp, fontFamily = FontFamily.Monospace, lineHeight = 14.sp)
                        }
                    }
                }
            }
        }
    }
}

@Composable
private fun TradeCard(t: Trade, isDayTrade: Boolean) {
    var expanded by remember { mutableStateOf(false) }
    val isSell = t.action.equals("SELL", ignoreCase = true)
    SectionCard(
        title = "${if (isSell) "Venda" else "Compra"} · ${t.ticker}",
        subtitle = Fmt.dateTime(t.timestamp),
        modifier = Modifier.animateContentSize().clickable { expanded = !expanded },
        trailing = {
            Row(horizontalArrangement = Arrangement.spacedBy(6.dp), verticalAlignment = Alignment.CenterVertically) {
                if (isSell && isDayTrade) {
                    Badge("DAY TRADE", CortexColors.Warning)
                }
                Badge(t.action.uppercase(), actionColor(t.action))
            }
        },
    ) {
        Row(verticalAlignment = Alignment.CenterVertically) {
            Text("${t.quantity.toLong()} × ${Fmt.brl(t.price)}", fontSize = 13.sp, modifier = Modifier.weight(1f))
            Text(Fmt.brl(t.total_value), fontWeight = FontWeight.Bold, fontSize = 14.sp)
        }
        val pnl = t.realizedPnl
        val fee = t.effectiveFee
        if (isSell && (pnl != null || fee != null)) {
            Spacer(Modifier.height(4.dp))
            Row(verticalAlignment = Alignment.CenterVertically) {
                if (pnl != null) {
                    Text(
                        "P&L real.: ${Fmt.brl(pnl)}",
                        fontSize = 12.sp,
                        fontWeight = FontWeight.SemiBold,
                        color = CortexColors.signed(pnl),
                        modifier = Modifier.weight(1f),
                    )
                } else {
                    Spacer(Modifier.weight(1f))
                }
                if (fee != null) {
                    Text(
                        "Taxas B3: ${Fmt.brl(fee)}",
                        fontSize = 11.sp,
                        color = CortexColors.TextMuted,
                    )
                }
            }
        } else if (!isSell && fee != null && fee > 0.0) {
            Spacer(Modifier.height(2.dp))
            Text("Taxas B3: ${Fmt.brl(fee)}", fontSize = 11.sp, color = CortexColors.TextMuted)
        }
        if (t.stop_loss != null && t.stop_loss > 0) {
            Text("Stop: ${Fmt.brl(t.stop_loss)}", fontSize = 11.sp, color = CortexColors.TextMuted)
        }
        val reason = t.reasoning
        if (!reason.isNullOrBlank()) {
            Spacer(Modifier.height(4.dp))
            Text(
                if (expanded) reason else reason.take(110) + if (reason.length > 110) "…" else "",
                fontSize = 12.sp, color = CortexColors.TextMuted,
            )
        }
    }
}

@Composable
private fun DecisionCard(d: Decision) {
    var expanded by remember { mutableStateOf(false) }
    val confPct = (d.confidence * 100.0).safeRoundToInt()
    SectionCard(
        title = d.ticker,
        subtitle = Fmt.dateTime(d.timestamp),
        modifier = Modifier.animateContentSize().clickable { expanded = !expanded },
        trailing = { Badge(d.action.uppercase(), actionColor(d.action)) },
    ) {
        Row(horizontalArrangement = Arrangement.spacedBy(12.dp)) {
            Column {
                Text("Confiança", fontSize = 10.sp, color = CortexColors.TextMuted)
                Text("$confPct%", fontWeight = FontWeight.Bold, color = CortexColors.Primary)
            }
            d.trend_signal?.let {
                Column {
                    Text("Tendência", fontSize = 10.sp, color = CortexColors.TextMuted)
                    Text(it, fontWeight = FontWeight.SemiBold, fontSize = 13.sp)
                }
            }
            d.sentiment_score?.takeIf { it.isFinite() }?.let {
                Column {
                    Text("Sentimento", fontSize = 10.sp, color = CortexColors.TextMuted)
                    Text(String.format(java.util.Locale.US, "%+.2f", it), fontWeight = FontWeight.SemiBold, color = CortexColors.signed(it))
                }
            }
        }
        val reason = d.reasoning
        if (!reason.isNullOrBlank()) {
            Spacer(Modifier.height(6.dp))
            Text(
                if (expanded) reason else reason.take(140) + if (reason.length > 140) "…" else "",
                fontSize = 12.sp, color = CortexColors.TextMuted,
            )
        }
        Spacer(Modifier.width(0.dp).fillMaxWidth())
    }
}
