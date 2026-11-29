package com.cortexia.monitor

import com.cortexia.monitor.data.CortexJson
import com.cortexia.monitor.data.DailyReport
import com.cortexia.monitor.data.StatusResponse
import com.cortexia.monitor.data.Trade
import com.cortexia.monitor.data.TradesResponse
import com.cortexia.monitor.stats.Stats
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotNull
import org.junit.Test

class StatsTest {
    @Test
    fun fifoMatchingConsolidatesFractionalTicker() {
        val trades = listOf(
            Trade(id = 1, ticker = "PETR4", action = "BUY", quantity = 100.0, price = 30.0, timestamp = "2026-11-10T10:00:00-03:00"),
            Trade(id = 2, ticker = "PETR4F", action = "BUY", quantity = 10.0, price = 32.0, timestamp = "2026-11-10T11:00:00-03:00"),
            Trade(id = 3, ticker = "PETR4", action = "SELL", quantity = 110.0, price = 33.0, timestamp = "2026-11-11T10:00:00-03:00"),
            Trade(id = 4, ticker = "VALE3", action = "BUY", quantity = 10.0, price = 60.0, timestamp = "2026-11-11T10:00:00-03:00"),
            Trade(id = 5, ticker = "VALE3", action = "SELL", quantity = 10.0, price = 55.0, timestamp = "2026-11-12T10:00:00-03:00"),
        )
        val s = Stats.trades(trades)
        assertEquals(2, s.closedTrades)
        assertEquals(1, s.wins)
        assertEquals(1, s.losses)
        assertEquals(310.0 - 50.0, s.realizedPnl, 0.001)
        assertEquals("PETR4", s.byTicker.first().ticker)
    }

    @Test
    fun performanceDrawdownAndReturns() {
        val reports = listOf(
            DailyReport(date = "2026-11-09", total_equity = 100.0),
            DailyReport(date = "2026-11-10", total_equity = 110.0),
            DailyReport(date = "2026-11-11", total_equity = 99.0),
            DailyReport(date = "2026-11-12", total_equity = 105.0, pnl_percent = 5.0),
        )
        val p = Stats.performance(reports)
        assertNotNull(p)
        assertEquals(5.0, p!!.periodReturnPct, 0.001)
        assertEquals(-10.0, p.maxDrawdownPct, 0.001)
        assertEquals(10.0, p.bestDayPct, 0.001)
        assertEquals("2026-11-11", p.worstDayDate)
    }

    @Test
    fun deduplicateDailyEliminatesIntradayInflationAndKeepsLatestSnapshot() {
        val prevDay = DailyReport(
            id = 1L,
            snapshot_date = "2026-11-12",
            timestamp = "2026-11-12T17:55:00-03:00",
            total_equity = 10_000.0,
            initial_capital = 10_000.0,
            buys_count = 3,
            sells_count = 1,
        )
        val intradayToday = (1..300).map { idx ->
            val hour = 10 + (idx / 60)
            val min = idx % 60
            DailyReport(
                id = 100L + idx,
                timestamp = String.format("2026-11-13T%02d:%02d:00-03:00", hour, min),
                total_equity = 10_000.0 + idx,
                initial_capital = 10_000.0,
                buys_count = 2,
                sells_count = 1,
                pnl_percent = idx / 100.0,
            )
        }
        val allRows = listOf(prevDay) + intradayToday.shuffled()
        val deduped = Stats.deduplicateDaily(allRows)
        assertEquals(2, deduped.size)
        assertEquals("2026-11-12", deduped[0].dayKey)
        assertEquals("2026-11-13", deduped[1].dayKey)
        assertEquals(10_300.0, deduped[1].total_equity, 0.001)

        val perf = Stats.performance(allRows)!!
        assertEquals(2, perf.days)
        assertEquals(5, perf.totalBuys)
        assertEquals(2, perf.totalSells)
        assertEquals(3.0, perf.periodReturnPct, 0.001)
    }

    @Test
    fun performanceNormalizesInitialCapitalDepositsAndWithdrawals() {
        val reports = listOf(
            DailyReport(date = "2026-11-10", total_equity = 10_000.0, initial_capital = 10_000.0),
            DailyReport(date = "2026-11-11", total_equity = 15_000.0, initial_capital = 15_000.0),
            DailyReport(date = "2026-11-12", total_equity = 11_000.0, initial_capital = 11_000.0),
        )
        val rets = Stats.dailyReturns(reports)
        assertEquals(3, rets.size)
        assertEquals(0.0, rets[1].second, 0.001)
        assertEquals(0.0, rets[2].second, 0.001)

        val perf = Stats.performance(reports)!!
        assertEquals(0.0, perf.maxDrawdownPct, 0.001)
    }

    @Test
    fun parsesBackendPayloadsTolerantly() {
        val status = """{"balance": 1000, "equity": 1500.5, "operational_equity": 1300.5, "total_equity": 1500.5,
            "free_cash": 300.5, "vault_reserve_cash": 200.0, "ai_allocated_capital": 1300.5,
            "buying_power": 300.5, "daily_pnl_percent": 1.25, "mode": "MAINTENANCE",
            "maintenance_mode": true, "panic_active": false,
            "positions": [{"ticker":"PETR4","quantity":100,
            "entry_price":30,"current_price":31,"stop_loss":null,"pnl":100,"pnl_percent":3.33,"do_not_touch":true}],
            "recent_decisions": [{"ticker":"VALE3","action":"HOLD","confidence":0.42,"timestamp":"2026-11-12T10:00:00-03:00",
            "environment":"homologation","is_simulated":true}],
            "market_status":"ABERTO","watchlist":["PETR4"],"environment":"homologation","is_simulation":true}"""
        val s = CortexJson.decodeFromString(StatusResponse.serializer(), status)
        assertEquals(1, s.positions.size)
        assertEquals(null, s.positions[0].stop_loss)
        assertEquals(true, s.positions[0].do_not_touch)
        assertEquals(1300.5, s.effectiveOperationalEquity, 0.001)
        assertEquals(1500.5, s.effectiveTotalEquity, 0.001)
        assertEquals(300.5, s.effectiveFreeCash, 0.001)
        assertEquals(200.0, s.effectiveVaultCash, 0.001)
        assertEquals(true, s.isMaintenance)
        assertEquals(false, s.isPanic)

        val trades = """{"success":true,"trades":[{"id":3,"ticker":"PETR4","action":"BUY","quantity":100,"price":30.5,
            "total_value":3050,"stop_loss":27.4,"timestamp":"2026-11-12T10:00:00-03:00","reasoning":null,
            "environment":"homologation","is_simulated":1}],"count":1,"environment":"homologation"}"""
        val t = CortexJson.decodeFromString(TradesResponse.serializer(), trades)
        assertEquals(3L, t.trades[0].id)
    }
}
