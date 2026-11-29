package com.cortexia.monitor

import com.cortexia.monitor.data.ApiClient
import com.cortexia.monitor.data.ApiException
import com.cortexia.monitor.data.AppEnvironment
import com.cortexia.monitor.data.AppPrefs
import com.cortexia.monitor.data.AuthException
import com.cortexia.monitor.data.CryptoEngine
import com.cortexia.monitor.data.DailyReport
import com.cortexia.monitor.data.FirstLoginRequiredException
import com.cortexia.monitor.data.InMemoryPrefsStore
import com.cortexia.monitor.data.ParsedLoginStep
import com.cortexia.monitor.data.Position
import com.cortexia.monitor.data.Repository
import com.cortexia.monitor.data.SelfHealingCipher
import com.cortexia.monitor.data.ServerUrlResolver
import com.cortexia.monitor.data.Snapshot
import com.cortexia.monitor.data.StatusResponse
import com.cortexia.monitor.data.isServerUnreachable
import com.cortexia.monitor.ui.Fmt
import com.cortexia.monitor.ui.components.safeRoundToInt
import com.cortexia.monitor.ui.screens.buildAllocationSlices
import com.cortexia.monitor.ui.screens.todayResult
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.IOException
import java.security.InvalidKeyException
import java.util.concurrent.Callable
import java.util.concurrent.Executors
import javax.crypto.AEADBadTagException

class V103FeaturesTest {

    @Test
    fun loginTotpRequiredDoesNotThrowAndReturnsChallenge() {
        val body = """{"success":true,"totp_required":true,"message":"Informe o código 2FA do autenticador.","user":{"username":"luke","is_owner_admin":true}}"""
        val step = ApiClient.parseLoginHttpResponse(
            httpCode = 200,
            body = body,
            setCookieHeaders = emptyList(),
            requestedUsername = "luke",
        )
        assertTrue(step is ParsedLoginStep.TotpChallenge)
        val challenge = step as ParsedLoginStep.TotpChallenge
        assertEquals("luke", challenge.username)
        assertEquals("Informe o código 2FA do autenticador.", challenge.message)
    }

    @Test
    fun loginSuccessParsesJsonTokenOrCookieAndAdminFlag() {
        val jsonTokenBody = """{"success":true,"token":"tok_json_123","csrf_token":"csrf_abc","user":{"username":"admin","is_owner_admin":true}}"""
        val step1 = ApiClient.parseLoginHttpResponse(200, jsonTokenBody, emptyList(), "admin") as ParsedLoginStep.Success
        assertEquals("tok_json_123", step1.token)
        assertEquals("csrf_abc", step1.csrfToken)
        assertEquals(true, step1.isOwnerAdmin)

        val cookieOnlyBody = """{"success":true,"totp_required":false,"user":{"username":"viewer","is_owner_admin":false}}"""
        val cookies = listOf("cortex_session=cookie_tok_999; HttpOnly; Path=/; SameSite=Lax")
        val step2 = ApiClient.parseLoginHttpResponse(200, cookieOnlyBody, cookies, "viewer") as ParsedLoginStep.Success
        assertEquals("cookie_tok_999", step2.token)
        assertEquals(false, step2.isOwnerAdmin)
    }

    @Test(expected = FirstLoginRequiredException::class)
    fun login403StructuredMustChangePasswordThrowsFirstLoginException() {
        val body = """{"detail":{"code":"MUST_CHANGE_PASSWORD","message":"Altere sua senha inicial no painel web."}}"""
        ApiClient.parseLoginHttpResponse(403, body, emptyList(), "novo_user")
    }

    @Test
    fun parseErrorDetailSupportsStructuredObjectsStringsAndValidationArrays() {
        val structured = ApiClient.parseErrorDetail(
            """{"detail":{"code":"MUST_CHANGE_PASSWORD","message":"Troca obrigatória no primeiro acesso."}}""",
            "fallback",
        )
        assertEquals("MUST_CHANGE_PASSWORD", structured.code)
        assertEquals("Troca obrigatória no primeiro acesso.", structured.message)

        val codeOnly = ApiClient.parseErrorDetail(
            """{"detail":{"code":"UNAUTHORIZED_ADMIN_ATTEMPT"}}""",
            "fallback",
        )
        assertEquals("UNAUTHORIZED_ADMIN_ATTEMPT", codeOnly.code)
        assertEquals("Recurso exclusivo da conta administrativa.", codeOnly.message)

        val plainString = ApiClient.parseErrorDetail(
            """{"detail":"Código 2FA inválido ou expirado."}""",
            "fallback",
        )
        assertNull(plainString.code)
        assertEquals("Código 2FA inválido ou expirado.", plainString.message)

        val validation422 = ApiClient.parseErrorDetail(
            """{"detail":[{"loc":["body","totp_code"],"msg":"deve ter 6 dígitos"}]}""",
            "fallback",
        )
        assertEquals("VALIDATION_ERROR", validation422.code)
        assertTrue(validation422.message.contains("totp_code: deve ter 6 dígitos"))
    }

    @Test
    fun serverUnreachableClassificationIgnoresClient4xxErrors() {
        assertFalse(ApiException(403, "Proibido", "UNAUTHORIZED_ADMIN_ATTEMPT").isServerUnreachable())
        assertFalse(ApiException(422, "Dados inválidos", "VALIDATION_ERROR").isServerUnreachable())
        assertFalse(AuthException("Sessão expirada").isServerUnreachable())
        assertTrue(IOException("timeout").isServerUnreachable())
        assertTrue(ApiException(502, "Bad Gateway").isServerUnreachable())
    }

    @Test
    fun environmentPortDerivationAndWalletQueryPaths() {
        val prodFromHost = ServerUrlResolver.normalizeForEnv("meu-cortex.local", AppEnvironment.PRODUCTION)
        assertEquals("http://meu-cortex.local:8000", prodFromHost)
        val homologDerived = ServerUrlResolver.deriveEnvUrl(prodFromHost, AppEnvironment.HOMOLOGATION)
        assertEquals("http://meu-cortex.local:9001", homologDerived)
        val backToProd = ServerUrlResolver.deriveEnvUrl(homologDerived, AppEnvironment.PRODUCTION)
        assertEquals("http://meu-cortex.local:8000", backToProd)

        assertEquals("/api/status?passive=1&wallet_id=3&probe_broker=true", Repository.statusPath(walletId = 3, probeBroker = true))
        assertEquals("/api/status?passive=1&wallet_id=3", Repository.statusPath(walletId = 3, probeBroker = false))
        assertEquals("/api/equity_curve?passive=1&mode=daily&days=30&limit=1000&wallet_id=2", Repository.equityCurvePath(30, 1000, 2))
        assertEquals("/api/trades?passive=1&limit=200&days=30&wallet_id=2", Repository.tradesPath(200, 30, 2))
    }

    @Test
    fun todayResultWorksPost1500BrtAndFallsBackToServerDailyPct() {
        val prevDay = DailyReport(
            id = 1L,
            snapshot_date = "2026-11-12",
            timestamp = "2026-11-12T17:50:00-03:00",
            total_equity = 10_000.0,
            initial_capital = 10_000.0,
        )
        val intradayRows = (1..320).map { i ->
            DailyReport(
                id = 10L + i,
                timestamp = String.format("2026-11-13T15:%02d:00-03:00", i % 60),
                total_equity = 10_250.0,
                initial_capital = 10_000.0,
            )
        }
        val snapWithHistory = Snapshot(
            status = StatusResponse(
                equity = 10_250.0,
                total_equity = 10_250.0,
                operational_equity = 8_250.0,
                daily_pnl_percent = 2.5,
                environment = "production",
                is_production = true,
                is_simulation = false,
            ),
            capital = null,
            trades = emptyList(),
            equityCurve = listOf(prevDay) + intradayRows,
            decisions = emptyList(),
            logs = emptyList(),
        )
        val res = todayResult(snapWithHistory, "2026-11-13")
        assertNotNull(res)
        assertEquals(250.0, res!!.first, 0.01)
        assertEquals(2.5, res.second, 0.01)

        val snapFallbackOnly = snapWithHistory.copy(equityCurve = intradayRows)
        val fallbackRes = todayResult(snapFallbackOnly, "2026-11-13")
        assertNotNull(fallbackRes)
        assertEquals(250.0, fallbackRes!!.first, 0.01)
        assertEquals(2.5, fallbackRes.second, 0.01)
    }

    @Test
    fun donutAllocationDoesNotDoubleCountAiAllocatedCapital() {
        val snap = Snapshot(
            status = StatusResponse(
                balance = 5_000.0,
                equity = 9_000.0,
                total_equity = 9_000.0,
                operational_equity = 5_000.0,
                free_cash = 2_000.0,
                vault_reserve_cash = 4_000.0,
                ai_allocated_capital = 5_000.0,
                environment = "production",
                is_production = true,
                is_simulation = false,
                positions = listOf(
                    Position(ticker = "PETR4", quantity = 100.0, entry_price = 30.0, current_price = 30.0),
                ),
            ),
            capital = null,
            trades = emptyList(),
            equityCurve = emptyList(),
            decisions = emptyList(),
            logs = emptyList(),
        )
        val slices = buildAllocationSlices(snap)
        val totalPlotted = slices.sumOf { it.second }
        assertEquals(9_000.0, totalPlotted, 0.001)
        assertEquals(3, slices.size)
        assertEquals("PETR4" to 3_000.0, slices[0])
        assertEquals("Caixa livre" to 2_000.0, slices[1])
        assertEquals("Cofre" to 4_000.0, slices[2])
    }

    @Test
    fun selfHealingCipherRecoversFromKeystoreCorruptionWithoutCrashing() {
        var keyGeneration = 1
        var deleteCount = 0
        var failNextEncryptOnce = false
        val fakeEngine = object : CryptoEngine {
            override fun encryptBytes(plain: ByteArray): ByteArray {
                if (failNextEncryptOnce) {
                    failNextEncryptOnce = false
                    throw InvalidKeyException("Key permanently invalidated")
                }
                return byteArrayOf(keyGeneration.toByte()) + plain
            }

            override fun decryptBytes(ivAndCiphertext: ByteArray): ByteArray {
                if (ivAndCiphertext.isEmpty() || ivAndCiphertext[0] != keyGeneration.toByte()) {
                    throw AEADBadTagException("GCM tag mismatch")
                }
                return ivAndCiphertext.copyOfRange(1, ivAndCiphertext.size)
            }

            override fun deleteKey() {
                deleteCount++
                keyGeneration++
            }
        }

        val store = InMemoryPrefsStore()
        val cipher = SelfHealingCipher(fakeEngine)
        val prefs = AppPrefs(store = store, cipher = cipher, defaultProdUrl = "", defaultHomologUrl = "")

        prefs.setSessionToken("tok_v1", AppEnvironment.PRODUCTION)
        assertEquals("tok_v1", prefs.sessionToken(AppEnvironment.PRODUCTION))

        keyGeneration = 99
        val corruptedRead = prefs.sessionToken(AppEnvironment.PRODUCTION)
        assertNull(corruptedRead)
        assertTrue(deleteCount >= 1)
        assertFalse(store.contains(AppEnvironment.PRODUCTION.scopedKey("token_enc")))

        failNextEncryptOnce = true
        prefs.setSessionToken("tok_v2", AppEnvironment.PRODUCTION)
        assertEquals("tok_v2", prefs.sessionToken(AppEnvironment.PRODUCTION))
    }

    @Test
    fun threadSafeFormattingAndNaNChartGuards() {
        assertEquals(0, Double.NaN.safeRoundToInt())
        assertEquals(0, Double.POSITIVE_INFINITY.safeRoundToInt())
        assertEquals(0, Float.NaN.safeRoundToInt())
        assertEquals("—", Fmt.brl(Double.NaN))

        val pool = Executors.newFixedThreadPool(8)
        try {
            val tasks = (1..200).map { idx ->
                Callable {
                    val v = idx * 1234.56
                    val formatted = Fmt.brl(v)
                    formatted.contains("R$")
                }
            }
            val results = pool.invokeAll(tasks).map { it.get() }
            assertTrue(results.all { it })
        } finally {
            pool.shutdownNow()
        }
    }
}
