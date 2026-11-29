package com.cortexia.monitor.stats

import com.cortexia.monitor.data.DailyReport
import com.cortexia.monitor.data.Decision
import com.cortexia.monitor.data.Trade
import kotlin.math.sqrt

data class PerformanceStats(
    val days: Int,
    val periodReturnPct: Double,
    val cumulativeReturnPct: Double,
    val maxDrawdownPct: Double,
    val bestDayPct: Double,
    val bestDayDate: String,
    val worstDayPct: Double,
    val worstDayDate: String,
    val avgDailyPct: Double,
    val volatilityPct: Double,
    val sharpe: Double,
    val positiveDaysPct: Double,
    val totalBuys: Int,
    val totalSells: Int,
)

data class TickerPnl(val ticker: String, val pnl: Double, val trades: Int)

data class TradeStats(
    val totalTrades: Int,
    val buys: Int,
    val sells: Int,
    val volume: Double,
    val closedTrades: Int,
    val wins: Int,
    val losses: Int,
    val winRatePct: Double,
    val realizedPnl: Double,
    val avgWin: Double,
    val avgLoss: Double,
    val profitFactor: Double,
    val bestTrade: Double,
    val worstTrade: Double,
    val byTicker: List<TickerPnl>,
    val totalFees: Double = 0.0,
)

data class DecisionStats(
    val total: Int,
    val buy: Int,
    val sell: Int,
    val hold: Int,
    val avgConfidencePct: Double,
)

object Stats {

    private fun isNewerOrEqualSnapshot(candidate: DailyReport, current: DailyReport): Boolean {
        val candTs = candidate.timestamp?.trim().orEmpty()
        val curTs = current.timestamp?.trim().orEmpty()
        if (candTs.isNotEmpty() && curTs.isNotEmpty() && candTs != curTs) {
            return candTs > curTs
        }
        val candId = candidate.id
        val curId = current.id
        if (candId != null && curId != null && candId != curId) {
            return candId > curId
        }
        val candDate = candidate.date.trim()
        val curDate = current.date.trim()
        if (candDate.length > 10 && curDate.length > 10 && candDate != curDate) {
            return candDate > curDate
        }
        return true
    }

    fun deduplicateDaily(reports: List<DailyReport>): List<DailyReport> {
        if (reports.isEmpty()) return emptyList()
        val byDay = LinkedHashMap<String, DailyReport>()
        for (item in reports) {
            val day = item.dayKey
            val eq = item.effectiveEquity
            if (day.length < 10 || eq <= 0.0) continue
            val normalized = item.copy(
                date = day,
                total_equity = if (item.total_equity > 0.0 && item.total_equity.isFinite()) item.total_equity else eq,
            )
            val prev = byDay[day]
            if (prev == null || isNewerOrEqualSnapshot(normalized, prev)) {
                byDay[day] = normalized
            }
        }
        return byDay.values.sortedBy { it.dayKey }
    }

    fun dailyReturns(reports: List<DailyReport>): List<Pair<String, Double>> {
        val sorted = deduplicateDaily(reports)
        if (sorted.isEmpty()) return emptyList()
        val out = mutableListOf<Pair<String, Double>>()
        val firstPct = sorted.first().daily_pnl_percent.takeIf { it.isFinite() } ?: 0.0
        out += sorted.first().dayKey to firstPct
        for (i in 1 until sorted.size) {
            val prevReport = sorted[i - 1]
            val curReport = sorted[i]
            val prevInit = prevReport.initial_capital
            val curInit = curReport.initial_capital
            val capDelta = if (prevInit > 0.0 && curInit > 0.0 && kotlin.math.abs(curInit - prevInit) > 0.01) {
                curInit - prevInit
            } else {
                0.0
            }
            val adjPrev = prevReport.total_equity + capDelta
            val dayRet = if (adjPrev > 0.0) {
                (curReport.total_equity - adjPrev) / adjPrev * 100.0
            } else {
                curReport.daily_pnl_percent
            }
            out += curReport.dayKey to (dayRet.takeIf { it.isFinite() } ?: 0.0)
        }
        return out
    }

    fun performance(reports: List<DailyReport>): PerformanceStats? {
        val sorted = deduplicateDaily(reports)
        if (sorted.isEmpty()) return null
        val rets = dailyReturns(sorted)
        val values = rets.map { it.second }
        val first = sorted.first()
        val last = sorted.last()

        val initDelta = if (
            first.initial_capital > 0.0 &&
            last.initial_capital > 0.0 &&
            kotlin.math.abs(last.initial_capital - first.initial_capital) > 0.01
        ) {
            last.initial_capital - first.initial_capital
        } else {
            0.0
        }
        val adjFirstEq = (first.total_equity + initDelta).takeIf { it > 0.0 } ?: first.total_equity

        var peak = sorted.first().total_equity
        var prevInit = sorted.first().initial_capital
        var maxDd = 0.0
        for (r in sorted) {
            if (prevInit > 0.0 && r.initial_capital > 0.0 && kotlin.math.abs(r.initial_capital - prevInit) > 0.01) {
                val adjPeak = peak + (r.initial_capital - prevInit)
                peak = if (adjPeak > 0.0) maxOf(adjPeak, r.total_equity) else r.total_equity
            }
            prevInit = r.initial_capital
            if (r.total_equity > peak) peak = r.total_equity
            if (peak > 0.0) {
                val dd = (r.total_equity - peak) / peak * 100.0
                if (dd.isFinite() && dd < maxDd) maxDd = dd
            }
        }
        val avg = values.average().takeIf { it.isFinite() } ?: 0.0
        val vol = if (values.size > 1) {
            sqrt(values.sumOf { (it - avg) * (it - avg) } / (values.size - 1)).takeIf { it.isFinite() } ?: 0.0
        } else {
            0.0
        }
        val best = rets.maxByOrNull { it.second }!!
        val worst = rets.minByOrNull { it.second }!!
        val periodRet = if (adjFirstEq > 0.0) (last.total_equity - adjFirstEq) / adjFirstEq * 100.0 else 0.0
        return PerformanceStats(
            days = sorted.size,
            periodReturnPct = periodRet.takeIf { it.isFinite() } ?: 0.0,
            cumulativeReturnPct = last.pnl_percent.takeIf { it.isFinite() } ?: 0.0,
            maxDrawdownPct = maxDd,
            bestDayPct = best.second,
            bestDayDate = best.first,
            worstDayPct = worst.second,
            worstDayDate = worst.first,
            avgDailyPct = avg,
            volatilityPct = vol,
            sharpe = if (vol > 0.0) (avg / vol * sqrt(252.0)).takeIf { it.isFinite() } ?: 0.0 else 0.0,
            positiveDaysPct = values.count { it > 0.0 } * 100.0 / values.size,
            totalBuys = sorted.sumOf { it.buys_count },
            totalSells = sorted.sumOf { it.sells_count },
        )
    }

    fun baseTicker(t: String): String {
        val up = t.trim().uppercase()
        return if (up.length >= 6 && up.endsWith("F") && up[up.length - 2].isDigit()) up.dropLast(1) else up
    }

    fun isDayTradeSell(sell: Trade, allTrades: List<Trade>): Boolean {
        if (!sell.action.equals("SELL", ignoreCase = true)) return false
        sell.explicitDayTrade?.let { return it }
        if (sell.reasoning?.contains("day trade", ignoreCase = true) == true ||
            sell.reasoning?.contains("day_trade", ignoreCase = true) == true
        ) {
            return true
        }
        val sellDay = sell.timestamp.trim().take(10)
        if (sellDay.length < 10) return false
        val targetTicker = baseTicker(sell.ticker)
        return allTrades.any { candidate ->
            candidate.action.equals("BUY", ignoreCase = true) &&
                baseTicker(candidate.ticker) == targetTicker &&
                candidate.timestamp.trim().take(10) == sellDay &&
                candidate.timestamp <= sell.timestamp
        }
    }

    fun trades(trades: List<Trade>): TradeStats {
        val sorted = trades.sortedWith(compareBy<Trade>({ it.timestamp }, { it.id ?: 0L }))
        val lots = HashMap<String, ArrayDeque<DoubleArray>>()
        val results = mutableListOf<Pair<String, Double>>()
        var totalFees = 0.0
        for (t in sorted) {
            val tradeFee = t.effectiveFee?.coerceAtLeast(0.0) ?: 0.0
            totalFees += tradeFee
            val key = baseTicker(t.ticker)
            val queue = lots.getOrPut(key) { ArrayDeque() }
            if (t.action.equals("BUY", ignoreCase = true)) {
                if (t.quantity > 0 && t.price.isFinite()) {
                    val unitBuyFee = if (tradeFee > 0.0) tradeFee / t.quantity else 0.0
                    queue.addLast(doubleArrayOf(t.quantity, t.price, unitBuyFee))
                }
            } else if (t.action.equals("SELL", ignoreCase = true)) {
                var remaining = t.quantity
                var fifoNetBeforeSellFee = 0.0
                var matched = 0.0
                while (remaining > 0 && queue.isNotEmpty()) {
                    val lot = queue.first()
                    val q = minOf(lot[0], remaining)
                    fifoNetBeforeSellFee += (t.price - lot[1] - lot[2]) * q
                    matched += q
                    lot[0] -= q
                    remaining -= q
                    if (lot[0] <= 1e-9) queue.removeFirst()
                }
                val serverPnl = t.realizedPnl
                if (serverPnl != null) {
                    results += key to serverPnl
                } else if (matched > 0 && fifoNetBeforeSellFee.isFinite()) {
                    val proratedSellFee = if (t.quantity > 0.0 && tradeFee > 0.0) {
                        tradeFee * (matched / t.quantity)
                    } else {
                        0.0
                    }
                    val fallbackPnl = fifoNetBeforeSellFee - proratedSellFee
                    if (fallbackPnl.isFinite()) {
                        results += key to fallbackPnl
                    }
                }
            }
        }
        val wins = results.filter { it.second > 0 }
        val losses = results.filter { it.second < 0 }
        val grossWin = wins.sumOf { it.second }
        val grossLoss = -losses.sumOf { it.second }
        val byTicker = results.groupBy { it.first }
            .map { (k, v) -> TickerPnl(k, v.sumOf { it.second }, v.size) }
            .sortedByDescending { it.pnl }
        return TradeStats(
            totalTrades = trades.size,
            buys = trades.count { it.action.equals("BUY", ignoreCase = true) },
            sells = trades.count { it.action.equals("SELL", ignoreCase = true) },
            volume = trades.sumOf { if (it.total_value.isFinite()) it.total_value else 0.0 },
            closedTrades = results.size,
            wins = wins.size,
            losses = losses.size,
            winRatePct = if (results.isNotEmpty()) wins.size * 100.0 / results.size else 0.0,
            realizedPnl = results.sumOf { it.second },
            avgWin = if (wins.isNotEmpty()) grossWin / wins.size else 0.0,
            avgLoss = if (losses.isNotEmpty()) -grossLoss / losses.size else 0.0,
            profitFactor = if (grossLoss > 0) grossWin / grossLoss else if (grossWin > 0) Double.POSITIVE_INFINITY else 0.0,
            bestTrade = results.maxOfOrNull { it.second } ?: 0.0,
            worstTrade = results.minOfOrNull { it.second } ?: 0.0,
            byTicker = byTicker,
            totalFees = totalFees,
        )
    }

    fun decisions(decisions: List<Decision>): DecisionStats = DecisionStats(
        total = decisions.size,
        buy = decisions.count { it.action.equals("BUY", ignoreCase = true) },
        sell = decisions.count { it.action.equals("SELL", ignoreCase = true) },
        hold = decisions.count { it.action.uppercase() !in setOf("BUY", "SELL") },
        avgConfidencePct = if (decisions.isNotEmpty()) {
            val avg = decisions.map { if (it.confidence.isFinite()) it.confidence else 0.0 }.average() * 100.0
            if (avg.isFinite()) avg else 0.0
        } else {
            0.0
        },
    )
}
