package com.cortexia.monitor

import com.cortexia.monitor.alerts.Alert
import com.cortexia.monitor.alerts.AlertKind
import com.cortexia.monitor.alerts.AlertProcessor
import com.cortexia.monitor.alerts.AlertRecord
import com.cortexia.monitor.alerts.MonitorWorker
import com.cortexia.monitor.data.ApiClient
import com.cortexia.monitor.data.AppEnvironment
import com.cortexia.monitor.data.AppPrefs
import com.cortexia.monitor.data.AuthException
import com.cortexia.monitor.data.CortexJson
import com.cortexia.monitor.data.CryptoBox
import com.cortexia.monitor.data.CryptoEngine
import com.cortexia.monitor.data.DailyReport
import com.cortexia.monitor.data.EnvironmentMismatchException
import com.cortexia.monitor.data.FirstLoginRequiredException
import com.cortexia.monitor.data.InMemoryPrefsStore
import com.cortexia.monitor.data.ParsedLoginStep
import com.cortexia.monitor.data.Repository
import com.cortexia.monitor.data.SecretCipher
import com.cortexia.monitor.data.SelfHealingCipher
import com.cortexia.monitor.data.StatusResponse
import com.cortexia.monitor.data.Trade
import com.cortexia.monitor.stats.Stats
import com.cortexia.monitor.ui.MainViewModel
import com.cortexia.monitor.ui.UiState
import com.cortexia.monitor.ui.screens.filterCurveWindow
import com.sun.net.httpserver.HttpExchange
import com.sun.net.httpserver.HttpServer
import kotlinx.coroutines.runBlocking
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.booleanOrNull
import kotlinx.serialization.json.contentOrNull
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Assert.fail
import org.junit.Test
import java.net.InetSocketAddress
import java.util.Collections
import java.util.concurrent.atomic.AtomicInteger
import javax.crypto.AEADBadTagException

class V110FeaturesTest {

    private val plainCipher = object : SecretCipher {
        override fun encrypt(plain: String): String = plain
        override fun decrypt(encoded: String, onCorrupted: (() -> Unit)?): String = encoded
    }

    private fun respondJson(exchange: HttpExchange, code: Int, body: String) {
        val bytes = body.toByteArray(Charsets.UTF_8)
        exchange.responseHeaders.add("Content-Type", "application/json; charset=utf-8")
        exchange.sendResponseHeaders(code, bytes.size.toLong())
        exchange.responseBody.use { it.write(bytes) }
    }

    @Test
    fun statsTradesUsesAuthoritativeRealizedPnlAndFeeIncludingMt5ReconciledSells() {
        val trades = listOf(
            Trade(
                id = 1,
                ticker = "BBAS3",
                action = "SELL",
                quantity = 200.0,
                price = 28.50,
                total_value = 5_700.0,
                realized_pnl = 342.85,
                fee = 1.71,
                timestamp = "2026-11-14T11:00:00-03:00",
            ),
            Trade(
                id = 2,
                ticker = "PETR4",
                action = "BUY",
                quantity = 100.0,
                price = 30.0,
                total_value = 3_000.0,
                fee = 0.90,
                timestamp = "2026-11-15T10:00:00-03:00",
            ),
            Trade(
                id = 3,
                ticker = "PETR4",
                action = "SELL",
                quantity = 100.0,
                price = 32.0,
                total_value = 3_200.0,
                realized_pnl = 198.14,
                fee = 0.96,
                timestamp = "2026-11-15T14:00:00-03:00",
            ),
            Trade(
                id = 4,
                ticker = "PETR4",
                action = "BUY",
                quantity = 100.0,
                price = 35.0,
                total_value = 3_500.0,
                fee = 1.00,
                timestamp = "2026-11-16T10:00:00-03:00",
            ),
            Trade(
                id = 5,
                ticker = "PETR4",
                action = "SELL",
                quantity = 100.0,
                price = 34.0,
                total_value = 3_400.0,
                realized_pnl = null,
                fee = 1.00,
                timestamp = "2026-11-17T10:00:00-03:00",
            ),
        )
        val s = Stats.trades(trades)
        assertEquals(3, s.closedTrades)
        assertEquals(2, s.wins)
        assertEquals(1, s.losses)
        assertEquals(342.85 + 198.14 - 102.0, s.realizedPnl, 0.001)
        assertEquals(1.71 + 0.90 + 0.96 + 1.00 + 1.00, s.totalFees, 0.001)
        val bbas = s.byTicker.single { it.ticker == "BBAS3" }
        assertEquals(342.85, bbas.pnl, 0.001)
        val petr = s.byTicker.single { it.ticker == "PETR4" }
        assertEquals(198.14 - 102.0, petr.pnl, 0.001)
    }

    @Test
    fun dayTradeDetectionRecognizesExplicitFlagsAndSameDayRoundTrips() {
        val buySameDay = Trade(id = 1, ticker = "VALE3F", action = "BUY", quantity = 50.0, price = 60.0, timestamp = "2026-11-17T10:15:00-03:00")
        val sellSameDay = Trade(id = 2, ticker = "VALE3", action = "SELL", quantity = 50.0, price = 61.5, timestamp = "2026-11-17T15:20:00-03:00")
        val sellSwing = Trade(id = 3, ticker = "ITUB4", action = "SELL", quantity = 100.0, price = 34.0, timestamp = "2026-11-17T16:00:00-03:00")
        val sellExplicit = Trade(id = 4, ticker = "WEGE3", action = "SELL", quantity = 100.0, price = 52.0, is_day_trade = true, timestamp = "2026-11-17T16:10:00-03:00")
        val all = listOf(buySameDay, sellSameDay, sellSwing, sellExplicit)

        assertTrue(Stats.isDayTradeSell(sellSameDay, all))
        assertFalse(Stats.isDayTradeSell(sellSwing, all))
        assertTrue(Stats.isDayTradeSell(sellExplicit, all))
        assertFalse(Stats.isDayTradeSell(buySameDay, all))
    }

    @Test
    fun loginPayloadRequestsMobileTokenAndPrefersMobileReadToken() {
        val rawPayload = ApiClient.buildLoginPayload("luke", "secret123", totpCode = "123456")
        val json = CortexJson.parseToJsonElement(rawPayload) as JsonObject
        assertEquals(true, (json["issue_mobile_token"] as? JsonPrimitive)?.booleanOrNull)
        assertEquals("Córtex Monitor Android", (json["mobile_app_name"] as? JsonPrimitive)?.contentOrNull)
        assertEquals("123456", (json["totp_code"] as? JsonPrimitive)?.contentOrNull)

        val respWithMobile = """{"success":true,"token":"web_session_xyz","mobile_read_token":"ctx_mob_998877","csrf_token":"csrf_1","user":{"username":"luke","is_owner_admin":true}}"""
        val stepMob = ApiClient.parseLoginHttpResponse(200, respWithMobile, emptyList(), "luke") as ParsedLoginStep.Success
        assertEquals("ctx_mob_998877", stepMob.token)

        val respBlankMobile = """{"success":true,"token":"web_fallback_1","mobile_read_token":"   ","csrf_token":"csrf_1","user":{"username":"luke","is_owner_admin":true}}"""
        val stepFallback = ApiClient.parseLoginHttpResponse(200, respBlankMobile, emptyList(), "luke") as ParsedLoginStep.Success
        assertEquals("web_fallback_1", stepFallback.token)
    }

    @Test
    fun fourOhOneClearsEnvTokenWithoutPasswordReplayAndNotifiesOnlyWhenDelivered() = runBlocking {
        val loginCalls = AtomicInteger(0)
        val statusCalls = AtomicInteger(0)
        val server = HttpServer.create(InetSocketAddress("127.0.0.1", 0), 0)
        server.createContext("/api/auth/login") { ex ->
            loginCalls.incrementAndGet()
            respondJson(ex, 401, """{"detail":"Invalid credentials"}""")
        }
        server.createContext("/api/auth/me") { ex ->
            respondJson(ex, 401, """{"detail":"Token revogado"}""")
        }
        server.createContext("/api/status") { ex ->
            statusCalls.incrementAndGet()
            respondJson(ex, 401, """{"detail":"Token revogado"}""")
        }
        server.start()
        try {
            val store = InMemoryPrefsStore().apply {
                putString("password_enc", "legacy_secret")
                putString("prod_password_enc", "legacy_prod_secret")
                putString("homolog_password_enc", "legacy_homolog_secret")
            }
            val prefs = AppPrefs(store = store, cipher = plainCipher, defaultProdUrl = "", defaultHomologUrl = "")
            assertFalse(store.contains("password_enc"))
            assertFalse(store.contains("prod_password_enc"))
            assertFalse(store.contains("homolog_password_enc"))

            val baseUrl = "http://127.0.0.1:${server.address.port}"
            prefs.setServerUrl(baseUrl, AppEnvironment.PRODUCTION)
            prefs.setSessionToken("ctx_mob_revoked_prod", AppEnvironment.PRODUCTION)
            prefs.setSessionToken("ctx_mob_valid_homolog", AppEnvironment.HOMOLOGATION)

            val repo = Repository(prefs)
            try {
                repo.fetchSnapshot(foreground = false, env = AppEnvironment.PRODUCTION)
                fail("Expected AuthException on 401")
            } catch (_: AuthException) {
            }

            assertEquals(0, loginCalls.get())
            assertNull(prefs.sessionToken(AppEnvironment.PRODUCTION))
            assertEquals("ctx_mob_valid_homolog", prefs.sessionToken(AppEnvironment.HOMOLOGATION))

            val deliveredTitles = mutableListOf<String>()
            AlertProcessor.processAuthExpiredWithNotifier(prefs, AppEnvironment.PRODUCTION) { _, _ ->
                false
            }
            assertFalse(prefs.alertState("prod", null).sessionNotified)
            assertTrue(prefs.alertState("prod", null).sessionExpired)

            AlertProcessor.processAuthExpiredWithNotifier(prefs, AppEnvironment.PRODUCTION) { alert, _ ->
                deliveredTitles += alert.title
                true
            }
            assertTrue(prefs.alertState("prod", null).sessionNotified)
            assertEquals(listOf("Sessão expirada em Produção :8000 — toque para reconectar"), deliveredTitles)

            AlertProcessor.processAuthExpiredWithNotifier(prefs, AppEnvironment.PRODUCTION) { alert, _ ->
                deliveredTitles += alert.title
                true
            }
            assertEquals(1, deliveredTitles.size)
        } finally {
            server.stop(0)
        }
    }

    @Test
    fun firstLoginRequiredRevokesTemporarySessionAndClearsLocalState() = runBlocking {
        val logoutAuthHeaders = Collections.synchronizedList(mutableListOf<String>())
        val server = HttpServer.create(InetSocketAddress("127.0.0.1", 0), 0)
        server.createContext("/api/auth/login") { ex ->
            respondJson(
                ex,
                200,
                """{"success":true,"must_change_password":true,"token":"temp_tok_first","csrf_token":"csrf_first"}""",
            )
        }
        server.createContext("/api/auth/logout") { ex ->
            logoutAuthHeaders += (ex.requestHeaders.getFirst("Authorization") ?: "")
            respondJson(ex, 200, """{"success":true}""")
        }
        server.start()
        try {
            val prefs = AppPrefs(store = InMemoryPrefsStore(), cipher = plainCipher, defaultProdUrl = "", defaultHomologUrl = "")
            prefs.setServerUrl("http://127.0.0.1:${server.address.port}", AppEnvironment.PRODUCTION)
            val api = ApiClient(prefs)
            try {
                api.login("novo", "inicial123", env = AppEnvironment.PRODUCTION)
                fail("Expected FirstLoginRequiredException")
            } catch (e: FirstLoginRequiredException) {
                assertTrue(e.message!!.contains("Cockpit Web"))
            }
            assertEquals(listOf("Bearer temp_tok_first"), logoutAuthHeaders)
            assertNull(prefs.sessionToken(AppEnvironment.PRODUCTION))
        } finally {
            server.stop(0)
        }
    }

    @Test
    fun perEnvironmentKeystoreIsolationProtectsProductionFromHomologCorruption() {
        assertEquals("cortex_monitor_key_prod", CryptoBox.keyAliasFor(AppEnvironment.PRODUCTION))
        assertEquals("cortex_monitor_key_homolog", CryptoBox.keyAliasFor(AppEnvironment.HOMOLOGATION))

        var prodGen = 1
        var homologGen = 1
        val prodEngine = object : CryptoEngine {
            override fun encryptBytes(plain: ByteArray): ByteArray = byteArrayOf(prodGen.toByte()) + plain
            override fun decryptBytes(ivAndCiphertext: ByteArray): ByteArray {
                if (ivAndCiphertext.isEmpty() || ivAndCiphertext[0] != prodGen.toByte()) {
                    throw AEADBadTagException("prod tag mismatch")
                }
                return ivAndCiphertext.copyOfRange(1, ivAndCiphertext.size)
            }
            override fun deleteKey() { prodGen++ }
        }
        val homologEngine = object : CryptoEngine {
            override fun encryptBytes(plain: ByteArray): ByteArray = byteArrayOf(homologGen.toByte()) + plain
            override fun decryptBytes(ivAndCiphertext: ByteArray): ByteArray {
                if (ivAndCiphertext.isEmpty() || ivAndCiphertext[0] != homologGen.toByte()) {
                    throw AEADBadTagException("homolog tag mismatch")
                }
                return ivAndCiphertext.copyOfRange(1, ivAndCiphertext.size)
            }
            override fun deleteKey() { homologGen++ }
        }
        val prodCipher = SelfHealingCipher(prodEngine)
        val homologCipher = SelfHealingCipher(homologEngine)
        val store = InMemoryPrefsStore()
        val prefs = AppPrefs(
            store = store,
            cipherForEnv = { env -> if (env == AppEnvironment.PRODUCTION) prodCipher else homologCipher },
            defaultProdUrl = "",
            defaultHomologUrl = "",
        )

        prefs.setSessionToken("ctx_mob_prod_live", AppEnvironment.PRODUCTION)
        prefs.setSessionToken("ctx_mob_homolog_sim", AppEnvironment.HOMOLOGATION)

        homologGen = 77
        assertNull(prefs.sessionToken(AppEnvironment.HOMOLOGATION))
        assertFalse(store.contains(AppEnvironment.HOMOLOGATION.scopedKey("token_enc")))
        assertEquals(1, prodGen)
        assertEquals("ctx_mob_prod_live", prefs.sessionToken(AppEnvironment.PRODUCTION))
    }

    @Test
    fun environmentMismatchGuardRejectsCrossWiredPortsAndSetServerUrlPreservesSibling() = runBlocking {
        val prefs = AppPrefs(store = InMemoryPrefsStore(), cipher = plainCipher, defaultProdUrl = "", defaultHomologUrl = "")
        prefs.setServerUrl("https://cortex.seudominio.com", AppEnvironment.PRODUCTION)
        prefs.setServerUrl("https://homolog.seudominio.com", AppEnvironment.HOMOLOGATION)
        assertEquals("https://cortex.seudominio.com", prefs.baseUrl(AppEnvironment.PRODUCTION))
        assertEquals("https://homolog.seudominio.com", prefs.baseUrl(AppEnvironment.HOMOLOGATION))
        assertEquals("", prefs.setServerUrl("ftp://invalido", AppEnvironment.HOMOLOGATION))
        assertEquals("https://homolog.seudominio.com", prefs.baseUrl(AppEnvironment.HOMOLOGATION))

        val server = HttpServer.create(InetSocketAddress("127.0.0.1", 0), 0)
        server.createContext("/api/auth/me") { ex ->
            respondJson(ex, 200, """{"success":true,"username":"admin","is_owner_admin":true}""")
        }
        server.createContext("/api/status") { ex ->
            respondJson(ex, 200, """{"environment":"production","is_production":true,"is_simulation":false,"market_status":"ABERTO","equity":50000}""")
        }
        server.createContext("/") { ex ->
            respondJson(ex, 200, """{"success":true}""")
        }
        server.start()
        try {
            prefs.setServerUrl("http://127.0.0.1:${server.address.port}", AppEnvironment.HOMOLOGATION)
            prefs.setSessionToken("ctx_mob_homolog", AppEnvironment.HOMOLOGATION)
            val repo = Repository(prefs)
            try {
                repo.fetchSnapshot(foreground = false, env = AppEnvironment.HOMOLOGATION)
                fail("Expected EnvironmentMismatchException when Homologation points to Production")
            } catch (e: EnvironmentMismatchException) {
                assertEquals(AppEnvironment.HOMOLOGATION, e.expected)
                assertEquals("production", e.actualEnvironment)
            }
        } finally {
            server.stop(0)
        }
    }

    @Test
    fun dualEnvironmentBackgroundCheckPollsProductionFirstWithPassiveFlag() = runBlocking {
        val callOrder = Collections.synchronizedList(mutableListOf<String>())
        val prodQueries = Collections.synchronizedList(mutableListOf<String>())
        var prodTradesJson = """{"success":true,"trades":[]}"""

        val prodServer = HttpServer.create(InetSocketAddress("127.0.0.1", 0), 0)
        prodServer.createContext("/api/status") { ex ->
            callOrder += "PROD"
            prodQueries += "${ex.requestURI.path}?${ex.requestURI.rawQuery}"
            respondJson(ex, 200, """{"environment":"production","is_production":true,"is_simulation":false,"market_status":"ABERTO","equity":80000,"total_equity":80000}""")
        }
        prodServer.createContext("/api/trades") { ex ->
            prodQueries += "${ex.requestURI.path}?${ex.requestURI.rawQuery}"
            respondJson(ex, 200, prodTradesJson)
        }
        prodServer.createContext("/") { ex ->
            prodQueries += "${ex.requestURI.path}?${ex.requestURI.rawQuery}"
            respondJson(ex, 200, """{"success":true}""")
        }

        val homologServer = HttpServer.create(InetSocketAddress("127.0.0.1", 0), 0)
        homologServer.createContext("/api/status") { ex ->
            callOrder += "HOMOLOG"
            respondJson(ex, 200, """{"environment":"homologation","is_production":false,"is_simulation":true,"market_status":"ABERTO","equity":100000,"total_equity":100000}""")
        }
        homologServer.createContext("/") { ex ->
            respondJson(ex, 200, """{"success":true}""")
        }

        prodServer.start()
        homologServer.start()
        try {
            val prefs = AppPrefs(store = InMemoryPrefsStore(), cipher = plainCipher, defaultProdUrl = "", defaultHomologUrl = "")
            prefs.setServerUrl("http://127.0.0.1:${prodServer.address.port}", AppEnvironment.PRODUCTION)
            prefs.setServerUrl("http://127.0.0.1:${homologServer.address.port}", AppEnvironment.HOMOLOGATION)
            prefs.setSessionToken("ctx_mob_prod_1", AppEnvironment.PRODUCTION)
            prefs.setSessionToken("ctx_mob_homolog_1", AppEnvironment.HOMOLOGATION)
            prefs.activeEnv = AppEnvironment.HOMOLOGATION

            val notifications = mutableListOf<Pair<Alert, AppEnvironment?>>()
            MonitorWorker.runDualEnvironmentCheck(prefs = prefs, retryDelayMs = 0L) { a, env ->
                notifications += a to env
                true
            }
            assertEquals(listOf("PROD", "HOMOLOG"), callOrder)
            assertTrue(prodQueries.all { it.contains("passive=1") })
            assertTrue(prodQueries.any { it.startsWith("/api/equity_curve?") && it.contains("mode=daily") })
            assertTrue(notifications.isEmpty())

            callOrder.clear()
            prodTradesJson = """{"success":true,"trades":[{"id":42,"ticker":"WEGE3","action":"BUY","quantity":100,"price":50,"total_value":5000,"timestamp":"2026-11-17T11:00:00-03:00"}]}"""
            MonitorWorker.runDualEnvironmentCheck(prefs = prefs, retryDelayMs = 0L) { a, env ->
                notifications += a to env
                true
            }
            assertEquals(listOf("PROD", "HOMOLOG"), callOrder)
            assertEquals(1, notifications.size)
            assertEquals(AlertKind.TRADE, notifications[0].first.kind)
            assertEquals(AppEnvironment.PRODUCTION, notifications[0].second)
        } finally {
            prodServer.stop(0)
            homologServer.stop(0)
        }
    }

    @Test
    fun sevenDaysChipTelemetryParsingAndAlertsBadgeClearanceWorkAccurately() {
        assertEquals(7, MainViewModel.resolveRequestChartDays(7))
        assertEquals(30, MainViewModel.resolveRequestChartDays(30))

        val twelveDays = (1..12).map { day ->
            DailyReport(date = String.format("2026-11-%02d", day), total_equity = 10_000.0 + day * 50)
        }
        val sevenFiltered = filterCurveWindow(twelveDays, 7)
        assertEquals(7, sevenFiltered.size)
        assertEquals("2026-11-06", sevenFiltered.first().dayKey)
        assertEquals("2026-11-12", sevenFiltered.last().dayKey)

        val statusJson = """{
            "environment":"production",
            "is_production":true,
            "is_simulation":false,
            "bova11_change_pct":-1.42,
            "tax_summary":{
                "reference_month":"2026-11",
                "monthly_exemption_limit":20000.0,
                "monthly_eligible_sales":14500.0,
                "remaining_tax_free_margin":5500.0,
                "estimated_darf":0.0
            },
            "health":{
                "status":"healthy",
                "cpu_percent":18.4,
                "ram_percent":46.2,
                "disk_percent":31.0
            },
            "engine_metrics":{
                "last_cycle_at":"2026-11-17T12:30:00-03:00"
            }
        }"""
        val parsed = CortexJson.decodeFromString(StatusResponse.serializer(), statusJson)
        val tax = parsed.parseTaxTelemetry(todayIso = "2026-11-17")
        assertNotNull(tax)
        assertEquals(20_000.0, tax!!.monthlyLimit, 0.01)
        assertEquals(14_500.0, tax.monthlyEligibleSales, 0.01)
        assertEquals(5_500.0, tax.remainingMargin, 0.01)
        assertEquals(0.0, tax.estimatedDarf, 0.01)
        assertEquals(72.5, tax.usagePct, 0.01)

        val health = parsed.parseEngineHealthTelemetry()
        assertEquals(18.4, health.cpuPct!!, 0.01)
        assertEquals(46.2, health.ramPct!!, 0.01)
        assertEquals(31.0, health.diskPct!!, 0.01)
        assertEquals("2026-11-17T12:30:00-03:00", health.lastCycleAt)
        assertEquals(-1.42, health.bova11ChangePct!!, 0.01)
        assertEquals(true, health.healthy)

        val now = 1_763_380_000_000L
        val rec = AlertRecord(now - 60_000L, "TRADE", "INFO", "COMPRA PETR4", "100 x R$ 30,00")
        val unreadState = UiState(history = listOf(rec), alertsLastSeenAt = 0L)
        assertTrue(unreadState.hasUnreadAlerts(nowMs = now))
        val seenState = unreadState.copy(alertsLastSeenAt = now)
        assertFalse(seenState.hasUnreadAlerts(nowMs = now))
    }

    @Test
    fun logoutFetchesPassiveMeCsrfForLegacyTokenAndDirectlyRevokesMobileReadToken() = runBlocking {
        val seenRequests = Collections.synchronizedList(mutableListOf<String>())
        val server = HttpServer.create(InetSocketAddress("127.0.0.1", 0), 0)
        server.createContext("/api/auth/me") { ex ->
            seenRequests += "ME:${ex.requestURI.rawQuery}"
            respondJson(ex, 200, """{"success":true,"username":"admin","csrf_token":"csrf_from_me"}""")
        }
        server.createContext("/api/auth/logout") { ex ->
            val auth = ex.requestHeaders.getFirst("Authorization") ?: ""
            val csrf = ex.requestHeaders.getFirst("X-CSRF-Token") ?: ""
            seenRequests += "LOGOUT:$auth|$csrf"
            respondJson(ex, 200, """{"success":true}""")
        }
        server.start()
        try {
            val prefs = AppPrefs(store = InMemoryPrefsStore(), cipher = plainCipher, defaultProdUrl = "", defaultHomologUrl = "")
            val url = "http://127.0.0.1:${server.address.port}"
            prefs.setServerUrl(url, AppEnvironment.PRODUCTION)
            prefs.setServerUrl(url, AppEnvironment.HOMOLOGATION)

            prefs.setSessionToken("legacy_web_tok", AppEnvironment.PRODUCTION)
            val api = ApiClient(prefs)
            api.logout(AppEnvironment.PRODUCTION)
            assertEquals(
                listOf("ME:passive=1", "LOGOUT:Bearer legacy_web_tok|csrf_from_me"),
                seenRequests.toList(),
            )
            assertNull(prefs.sessionToken(AppEnvironment.PRODUCTION))

            seenRequests.clear()
            prefs.setSessionToken("ctx_mob_direct_revoke", AppEnvironment.HOMOLOGATION)
            api.logout(AppEnvironment.HOMOLOGATION)
            assertEquals(
                listOf("LOGOUT:Bearer ctx_mob_direct_revoke|"),
                seenRequests.toList(),
            )
            assertNull(prefs.sessionToken(AppEnvironment.HOMOLOGATION))
        } finally {
            server.stop(0)
        }
    }
}
