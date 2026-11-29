package com.cortexia.monitor.alerts

import android.content.Context
import com.cortexia.monitor.data.AppEnvironment
import com.cortexia.monitor.data.AppPrefs
import com.cortexia.monitor.data.Snapshot
import com.cortexia.monitor.data.isServerUnreachable
import com.cortexia.monitor.data.num
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import java.time.LocalDate
import java.time.ZoneId

object AlertProcessor {
    private val mutex = Mutex()
    private val B3_ZONE: ZoneId = ZoneId.of("America/Sao_Paulo")
    private const val MAX_NOTIFICATIONS_PER_RUN = 6

    private val _historyVersion = MutableStateFlow(0L)
    val historyVersion: StateFlow<Long> = _historyVersion

    fun todayB3(): String = LocalDate.now(B3_ZONE).toString()

    suspend fun processSuccess(ctx: Context, prefs: AppPrefs, snap: Snapshot) =
        processSuccessWithNotifier(prefs, snap) { alert, env -> Notifier.show(ctx, alert, env) }

    internal suspend fun processSuccessWithNotifier(
        prefs: AppPrefs,
        snap: Snapshot,
        notifyFn: (Alert, AppEnvironment?) -> Boolean,
    ) = mutex.withLock {
        val env = snap.envTarget
        val envKey = env.keyPrefix
        val walletId = snap.selectedWalletId ?: snap.status.active_wallet?.id
        val initCap = snap.capital?.capital.num("initial_capital")
            ?: snap.status.effectiveInitialCapital
        val input = AlertInput(
            marketStatus = snap.status.market_status,
            environment = snap.status.environment,
            equity = snap.status.effectiveTotalEquity,
            positions = snap.status.positions,
            trades = snap.trades,
            dailyReports = snap.equityCurve,
            logs = snap.logs,
            walletId = walletId,
            initialCapital = initCap,
            dailyPnlPercent = snap.status.daily_pnl_percent,
        )
        val current = prefs.alertState(envKey, walletId)
        val (next, alerts) = AlertRules.onSuccess(current, prefs.alertConfig, input, todayB3())
        prefs.setAlertState(envKey, walletId, next)
        dispatchWithNotifier(prefs, alerts, env, notifyFn)
    }

    suspend fun processFailure(
        ctx: Context,
        prefs: AppPrefs,
        error: Throwable,
        threshold: Int,
        env: AppEnvironment = prefs.activeEnv,
    ) = processFailureWithNotifier(prefs, error, threshold, env) { alert, targetEnv ->
        Notifier.show(ctx, alert, targetEnv)
    }

    internal suspend fun processFailureWithNotifier(
        prefs: AppPrefs,
        error: Throwable,
        threshold: Int,
        env: AppEnvironment = prefs.activeEnv,
        notifyFn: (Alert, AppEnvironment?) -> Boolean,
    ) = mutex.withLock {
        if (!error.isServerUnreachable()) return@withLock
        val walletId = prefs.selectedWalletId(env)
        val current = prefs.alertState(env.keyPrefix, walletId)
        val (next, alerts) = AlertRules.onFailure(
            current,
            prefs.alertConfig,
            error.message ?: error.javaClass.simpleName,
            threshold,
        )
        prefs.setAlertState(env.keyPrefix, walletId, next)
        dispatchWithNotifier(prefs, alerts, env, notifyFn)
    }

    suspend fun processAuthExpired(
        ctx: Context,
        prefs: AppPrefs,
        env: AppEnvironment = prefs.activeEnv,
    ) = processAuthExpiredWithNotifier(prefs, env) { alert, targetEnv ->
        Notifier.show(ctx, alert, targetEnv)
    }

    internal suspend fun processAuthExpiredWithNotifier(
        prefs: AppPrefs,
        env: AppEnvironment = prefs.activeEnv,
        notifyFn: (Alert, AppEnvironment?) -> Boolean,
    ) = mutex.withLock {
        val walletId = prefs.selectedWalletId(env)
        val current = prefs.alertState(env.keyPrefix, walletId)
        if (current.sessionNotified) return@withLock
        val (candidateNext, alerts) = AlertRules.onAuthExpired(current, env)
        if (alerts.isEmpty()) return@withLock
        val now = System.currentTimeMillis()
        if (!current.sessionExpired) {
            prefs.addAlertHistory(alerts.map {
                AlertRecord(now, it.kind.name, it.kind.severity.name, it.title, it.message)
            })
            _historyVersion.value = now
        }
        val delivered = alerts.all { notifyFn(it, env) }
        prefs.setAlertState(
            env.keyPrefix,
            walletId,
            candidateNext.copy(sessionExpired = true, sessionNotified = delivered),
        )
    }

    fun dispatch(
        ctx: Context,
        prefs: AppPrefs,
        alerts: List<Alert>,
        env: AppEnvironment? = null,
    ) = dispatchWithNotifier(prefs, alerts, env) { alert, targetEnv ->
        Notifier.show(ctx, alert, targetEnv)
    }

    internal fun dispatchWithNotifier(
        prefs: AppPrefs,
        alerts: List<Alert>,
        env: AppEnvironment?,
        notifyFn: (Alert, AppEnvironment?) -> Boolean,
    ) {
        if (alerts.isEmpty()) return
        val now = System.currentTimeMillis()
        prefs.addAlertHistory(alerts.map {
            AlertRecord(now, it.kind.name, it.kind.severity.name, it.title, it.message)
        })
        if (alerts.size <= MAX_NOTIFICATIONS_PER_RUN) {
            alerts.forEach { notifyFn(it, env) }
        } else {
            alerts.take(MAX_NOTIFICATIONS_PER_RUN - 1).forEach { notifyFn(it, env) }
            notifyFn(
                Alert(
                    AlertKind.ENGINE,
                    "+${alerts.size - MAX_NOTIFICATIONS_PER_RUN + 1} alertas",
                    "Abra o app para ver o histórico completo.",
                ),
                env,
            )
        }
        _historyVersion.value = now
    }
}
