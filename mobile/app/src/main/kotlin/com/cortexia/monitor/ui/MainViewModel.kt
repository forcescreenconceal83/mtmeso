package com.cortexia.monitor.ui

import android.app.Application
import androidx.lifecycle.AndroidViewModel
import androidx.lifecycle.viewModelScope
import com.cortexia.monitor.alerts.Alert
import com.cortexia.monitor.alerts.AlertConfig
import com.cortexia.monitor.alerts.AlertKind
import com.cortexia.monitor.alerts.AlertProcessor
import com.cortexia.monitor.alerts.AlertRecord
import com.cortexia.monitor.alerts.MonitorWorker
import com.cortexia.monitor.data.AppEnvironment
import com.cortexia.monitor.data.AppPrefs
import com.cortexia.monitor.data.AuthException
import com.cortexia.monitor.data.EnvironmentMismatchException
import com.cortexia.monitor.data.FirstLoginRequiredException
import com.cortexia.monitor.data.LoginOutcome
import com.cortexia.monitor.data.Repository
import com.cortexia.monitor.data.Snapshot
import com.cortexia.monitor.data.WalletInfo
import com.cortexia.monitor.data.isServerUnreachable
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import java.net.ConnectException
import java.net.SocketTimeoutException
import java.net.UnknownHostException

data class UiState(
    val activeEnv: AppEnvironment = AppEnvironment.PRODUCTION,
    val serverUrl: String = "",
    val serverUrlError: String? = null,
    val serverUrlSaved: Boolean = false,
    val loggedIn: Boolean = false,
    val username: String = "",
    val loading: Boolean = false,
    val snapshot: Snapshot? = null,
    val wallets: List<WalletInfo> = emptyList(),
    val selectedWalletId: Int? = null,
    val error: String? = null,
    val offline: Boolean = false,
    val lastUpdate: Long? = null,
    val loginInProgress: Boolean = false,
    val loginError: String? = null,
    val totpRequired: Boolean = false,
    val totpPromptMessage: String? = null,
    val history: List<AlertRecord> = emptyList(),
    val alertsLastSeenAt: Long = 0L,
    val config: AlertConfig = AlertConfig(),
    val chartDays: Int = 30,
    val fgRefreshSec: Int = 15,
    val bgEnabled: Boolean = true,
    val bgIntervalMin: Int = 15,
    val remember: Boolean = true,
) {
    fun hasUnreadAlerts(nowMs: Long = System.currentTimeMillis()): Boolean {
        val cutoff = maxOf(alertsLastSeenAt, nowMs - 86_400_000L)
        return history.any { it.timestamp > cutoff }
    }
}

class MainViewModel(app: Application) : AndroidViewModel(app) {
    private val prefs = AppPrefs(app)
    private val repo = Repository(prefs)
    private val refreshMutex = Mutex()
    private var lastHeartbeat = 0L

    private var pendingUser: String = ""
    private var pendingPass: String = ""
    private var pendingRemember: Boolean = true

    private val _state = MutableStateFlow(initialState())
    val state: StateFlow<UiState> = _state

    companion object {
        fun resolveRequestChartDays(chartDays: Int): Int = maxOf(chartDays, 7)
    }

    init {
        viewModelScope.launch {
            AlertProcessor.historyVersion.collect {
                _state.update {
                    it.copy(
                        history = prefs.alertHistory(),
                        alertsLastSeenAt = prefs.alertsLastSeenAt,
                    )
                }
            }
        }
    }

    private fun initialState(): UiState {
        val env = prefs.activeEnv
        return UiState(
            activeEnv = env,
            serverUrl = prefs.baseUrl(env),
            loggedIn = prefs.isLoggedIn(env) && prefs.baseUrl(env).isNotBlank(),
            username = prefs.username(env),
            selectedWalletId = prefs.selectedWalletId(env),
            history = prefs.alertHistory(),
            alertsLastSeenAt = prefs.alertsLastSeenAt,
            config = prefs.alertConfig,
            chartDays = prefs.chartDays,
            fgRefreshSec = prefs.foregroundRefreshSec,
            bgEnabled = prefs.backgroundEnabled,
            bgIntervalMin = prefs.backgroundIntervalMin,
            remember = prefs.rememberCredentials(env),
        )
    }

    suspend fun foregroundLoop() {
        while (true) {
            if (_state.value.loggedIn) {
                refresh()
                val now = System.currentTimeMillis()
                if (now - lastHeartbeat > 4 * 60_000L && !_state.value.offline) {
                    lastHeartbeat = now
                    repo.api.heartbeat(prefs.activeEnv)
                }
            }
            delay(prefs.foregroundRefreshSec * 1000L)
        }
    }

    fun refreshNow() {
        viewModelScope.launch { refresh() }
    }

    private suspend fun refresh() = refreshMutex.withLock {
        val env = prefs.activeEnv
        if (!_state.value.loggedIn) return@withLock
        _state.update { it.copy(loading = true) }
        try {
            val snap = repo.fetchSnapshot(
                chartDays = resolveRequestChartDays(prefs.chartDays),
                foreground = true,
                env = env,
            )
            if (prefs.activeEnv != env) {
                _state.update { it.copy(loading = false) }
                return@withLock
            }
            AlertProcessor.processSuccess(getApplication(), prefs, snap)
            _state.update {
                it.copy(
                    loading = false,
                    snapshot = snap,
                    wallets = snap.wallets,
                    selectedWalletId = snap.selectedWalletId,
                    username = prefs.username(env),
                    error = null,
                    offline = false,
                    lastUpdate = snap.fetchedAt,
                    history = prefs.alertHistory(),
                )
            }
        } catch (e: AuthException) {
            prefs.clearSession(env)
            _state.update {
                it.copy(
                    loading = false,
                    loggedIn = false,
                    offline = false,
                    loginError = e.message,
                    snapshot = null,
                )
            }
        } catch (e: FirstLoginRequiredException) {
            prefs.logoutCompletely(env)
            _state.update {
                it.copy(
                    loading = false,
                    loggedIn = false,
                    offline = false,
                    loginError = e.message,
                    snapshot = null,
                )
            }
        } catch (e: EnvironmentMismatchException) {
            _state.update {
                it.copy(
                    loading = false,
                    offline = false,
                    snapshot = null,
                    error = e.message,
                )
            }
        } catch (e: Exception) {
            if (e.isServerUnreachable()) {
                AlertProcessor.processFailure(getApplication(), prefs, e, threshold = 3, env = env)
                _state.update {
                    it.copy(
                        loading = false,
                        offline = true,
                        error = e.message ?: e.javaClass.simpleName,
                        history = prefs.alertHistory(),
                    )
                }
            } else {
                _state.update {
                    it.copy(
                        loading = false,
                        offline = false,
                        error = e.message ?: e.javaClass.simpleName,
                        history = prefs.alertHistory(),
                    )
                }
            }
        }
    }

    private fun mapLoginExceptionMessage(e: Exception): String = when (e) {
        is UnknownHostException, is ConnectException, is SocketTimeoutException ->
            "Não foi possível conectar ao servidor do Córtex IA (${prefs.baseUrl(prefs.activeEnv)}). Verifique o endereço e sua conexão."
        else -> e.message ?: "Falha no login."
    }

    private suspend fun finalizeAuthenticatedLogin(remember: Boolean, env: AppEnvironment) {
        prefs.setRememberCredentials(remember, env)
        pendingPass = ""
        MonitorWorker.schedule(getApplication())
        lastHeartbeat = System.currentTimeMillis()
        _state.update {
            it.copy(
                activeEnv = env,
                serverUrl = prefs.baseUrl(env),
                serverUrlError = null,
                serverUrlSaved = false,
                loggedIn = true,
                loginInProgress = false,
                totpRequired = false,
                totpPromptMessage = null,
                loginError = null,
                username = prefs.username(env),
                remember = remember,
                error = null,
                offline = false,
            )
        }
        refresh()
    }

    fun login(serverUrlInput: String, username: String, password: String, remember: Boolean) {
        viewModelScope.launch {
            val env = prefs.activeEnv
            if (serverUrlInput.isNotBlank()) {
                val normalized = prefs.setServerUrl(serverUrlInput, env)
                if (normalized.isEmpty()) {
                    _state.update {
                        it.copy(loginError = "Endereço do servidor inválido. Use http://<servidor>:${env.defaultPort} ou https://<dominio>.")
                    }
                    return@launch
                }
            }
            val effectiveUrl = prefs.baseUrl(env)
            if (effectiveUrl.isBlank()) {
                _state.update {
                    it.copy(loginError = "Informe o endereço do servidor Córtex IA (ex.: http://meu-servidor:${env.defaultPort}).")
                }
                return@launch
            }
            _state.update { it.copy(serverUrl = effectiveUrl, loginInProgress = true, loginError = null) }
            try {
                when (val outcome = repo.api.login(username.trim(), password, env = env)) {
                    is LoginOutcome.TotpRequired -> {
                        pendingUser = username.trim()
                        pendingPass = password
                        pendingRemember = remember
                        _state.update {
                            it.copy(
                                loginInProgress = false,
                                totpRequired = true,
                                totpPromptMessage = outcome.message,
                                loginError = null,
                            )
                        }
                    }
                    is LoginOutcome.Authenticated -> {
                        finalizeAuthenticatedLogin(remember, env)
                    }
                }
            } catch (e: Exception) {
                pendingPass = ""
                _state.update { it.copy(loginInProgress = false, loginError = mapLoginExceptionMessage(e)) }
            }
        }
    }

    fun verifyTwoFactor(code: String, isRecoveryCode: Boolean) {
        val cleanCode = code.trim()
        if (cleanCode.isEmpty() || pendingUser.isBlank() || pendingPass.isEmpty()) return
        viewModelScope.launch {
            val env = prefs.activeEnv
            _state.update { it.copy(loginInProgress = true, loginError = null) }
            try {
                val outcome = repo.api.login(
                    username = pendingUser,
                    password = pendingPass,
                    totpCode = if (!isRecoveryCode) cleanCode else null,
                    recoveryCode = if (isRecoveryCode) cleanCode else null,
                    env = env,
                )
                when (outcome) {
                    is LoginOutcome.Authenticated -> {
                        finalizeAuthenticatedLogin(pendingRemember, env)
                    }
                    is LoginOutcome.TotpRequired -> {
                        _state.update {
                            it.copy(
                                loginInProgress = false,
                                loginError = outcome.message,
                            )
                        }
                    }
                }
            } catch (e: Exception) {
                _state.update { it.copy(loginInProgress = false, loginError = mapLoginExceptionMessage(e)) }
            }
        }
    }

    fun cancelTwoFactor() {
        pendingPass = ""
        _state.update {
            it.copy(
                totpRequired = false,
                totpPromptMessage = null,
                loginError = null,
                loginInProgress = false,
            )
        }
    }

    fun selectEnvironment(env: AppEnvironment) {
        if (prefs.activeEnv == env && _state.value.activeEnv == env) return
        pendingPass = ""
        prefs.activeEnv = env
        val hasSession = prefs.isLoggedIn(env) && prefs.baseUrl(env).isNotBlank()
        _state.update {
            it.copy(
                activeEnv = env,
                serverUrl = prefs.baseUrl(env),
                serverUrlError = null,
                serverUrlSaved = false,
                loggedIn = hasSession,
                username = prefs.username(env),
                remember = prefs.rememberCredentials(env),
                selectedWalletId = prefs.selectedWalletId(env),
                snapshot = null,
                wallets = emptyList(),
                loading = hasSession,
                error = null,
                offline = false,
                totpRequired = false,
                totpPromptMessage = null,
                loginError = null,
            )
        }
        if (hasSession) {
            refreshNow()
        }
    }

    fun selectWallet(walletId: Int) {
        val env = prefs.activeEnv
        if (prefs.selectedWalletId(env) == walletId && _state.value.selectedWalletId == walletId) return
        prefs.setSelectedWalletId(walletId, env)
        _state.update { it.copy(selectedWalletId = walletId) }
        refreshNow()
    }

    fun updateServerUrl(rawUrl: String) {
        val env = prefs.activeEnv
        val trimmed = rawUrl.trim()
        if (trimmed.isEmpty()) {
            _state.update {
                it.copy(
                    serverUrlError = "Endereço inválido: informe http://<servidor>:${env.defaultPort} ou https://<dominio>.",
                    serverUrlSaved = false,
                )
            }
            return
        }
        val normalized = prefs.setServerUrl(trimmed, env)
        if (normalized.isEmpty()) {
            _state.update {
                it.copy(
                    serverUrlError = "Endereço inválido: informe http://<servidor>:${env.defaultPort} ou https://<dominio>.",
                    serverUrlSaved = false,
                )
            }
            return
        }
        _state.update {
            it.copy(
                serverUrl = normalized,
                serverUrlError = null,
                serverUrlSaved = true,
                error = null,
                loginError = null,
            )
        }
        if (_state.value.loggedIn) {
            refreshNow()
        }
    }

    fun clearServerUrlFeedback() {
        if (_state.value.serverUrlError != null || _state.value.serverUrlSaved) {
            _state.update { it.copy(serverUrlError = null, serverUrlSaved = false) }
        }
    }

    fun markAlertsSeen(seenAt: Long = System.currentTimeMillis()) {
        val newest = _state.value.history.maxOfOrNull { it.timestamp } ?: 0L
        val effective = maxOf(seenAt, newest)
        if (effective > prefs.alertsLastSeenAt) {
            prefs.alertsLastSeenAt = effective
        }
        _state.update { it.copy(alertsLastSeenAt = prefs.alertsLastSeenAt) }
    }

    fun logout() {
        viewModelScope.launch {
            val env = prefs.activeEnv
            repo.api.logout(env)
            val anyOtherSession = AppEnvironment.entries.any { other ->
                other != env && prefs.isLoggedIn(other)
            }
            if (!anyOtherSession) {
                MonitorWorker.cancel(getApplication())
            }
            _state.update { initialState().copy(loggedIn = false) }
        }
    }

    fun updateConfig(cfg: AlertConfig) {
        prefs.alertConfig = cfg
        _state.update { it.copy(config = cfg) }
    }

    fun setChartDays(days: Int) {
        prefs.chartDays = days
        _state.update { it.copy(chartDays = days) }
        refreshNow()
    }

    fun setForegroundRefresh(sec: Int) {
        prefs.foregroundRefreshSec = sec
        _state.update { it.copy(fgRefreshSec = prefs.foregroundRefreshSec) }
    }

    fun setBackground(enabled: Boolean, intervalMin: Int) {
        prefs.backgroundEnabled = enabled
        prefs.backgroundIntervalMin = intervalMin
        MonitorWorker.schedule(getApplication())
        _state.update { it.copy(bgEnabled = enabled, bgIntervalMin = prefs.backgroundIntervalMin) }
    }

    fun clearHistory() {
        prefs.clearAlertHistory()
        _state.update { it.copy(history = emptyList()) }
    }

    fun testNotification() {
        AlertProcessor.dispatch(
            getApplication(),
            prefs,
            listOf(Alert(AlertKind.RECOVERED, "Teste de notificação", "Se você está vendo isto, os alertas do Córtex Monitor estão funcionando.")),
            prefs.activeEnv,
        )
    }
}
