package com.cortexia.monitor.alerts

import android.content.Context
import androidx.work.Constraints
import androidx.work.CoroutineWorker
import androidx.work.ExistingPeriodicWorkPolicy
import androidx.work.NetworkType
import androidx.work.PeriodicWorkRequestBuilder
import androidx.work.WorkManager
import androidx.work.WorkerParameters
import com.cortexia.monitor.data.AppEnvironment
import com.cortexia.monitor.data.AppPrefs
import com.cortexia.monitor.data.AuthException
import com.cortexia.monitor.data.FirstLoginRequiredException
import com.cortexia.monitor.data.Repository
import com.cortexia.monitor.data.isServerUnreachable
import kotlinx.coroutines.delay
import java.util.concurrent.TimeUnit

class MonitorWorker(ctx: Context, params: WorkerParameters) : CoroutineWorker(ctx, params) {

    override suspend fun doWork(): Result {
        val prefs = AppPrefs(applicationContext)
        val repo = Repository(prefs)
        runDualEnvironmentCheck(
            prefs = prefs,
            repo = repo,
            retryDelayMs = 15_000L,
            notifyFn = { alert, env -> Notifier.show(applicationContext, alert, env) },
        )
        return Result.success()
    }

    companion object {
        private const val WORK_NAME = "cortex_monitor_periodic"
        val MONITORED_ENVIRONMENTS: List<AppEnvironment> = listOf(
            AppEnvironment.PRODUCTION,
            AppEnvironment.HOMOLOGATION,
        )

        internal suspend fun runDualEnvironmentCheck(
            prefs: AppPrefs,
            repo: Repository = Repository(prefs),
            retryDelayMs: Long = 15_000L,
            notifyFn: (Alert, AppEnvironment?) -> Boolean,
        ) {
            for (env in MONITORED_ENVIRONMENTS) {
                if (prefs.baseUrl(env).isBlank()) continue
                if (!prefs.isLoggedIn(env)) {
                    val wid = prefs.selectedWalletId(env)
                    val state = prefs.alertState(env.keyPrefix, wid)
                    if (state.sessionExpired && !state.sessionNotified) {
                        AlertProcessor.processAuthExpiredWithNotifier(prefs, env, notifyFn)
                    }
                    continue
                }
                checkSingleEnvironment(prefs, repo, env, retryDelayMs, notifyFn)
            }
        }

        private suspend fun checkSingleEnvironment(
            prefs: AppPrefs,
            repo: Repository,
            env: AppEnvironment,
            retryDelayMs: Long,
            notifyFn: (Alert, AppEnvironment?) -> Boolean,
        ) {
            suspend fun fetch() = repo.fetchSnapshot(
                chartDays = 7,
                tradesLimit = 50,
                decisionsLimit = 1,
                logsLimit = 200,
                foreground = false,
                env = env,
            )

            val snapshot = try {
                fetch()
            } catch (_: AuthException) {
                prefs.clearSession(env)
                AlertProcessor.processAuthExpiredWithNotifier(prefs, env, notifyFn)
                return
            } catch (_: FirstLoginRequiredException) {
                prefs.logoutCompletely(env)
                return
            } catch (first: Exception) {
                if (!first.isServerUnreachable()) {
                    return
                }
                if (retryDelayMs > 0L) {
                    delay(retryDelayMs)
                }
                try {
                    fetch()
                } catch (_: AuthException) {
                    prefs.clearSession(env)
                    AlertProcessor.processAuthExpiredWithNotifier(prefs, env, notifyFn)
                    return
                } catch (_: FirstLoginRequiredException) {
                    prefs.logoutCompletely(env)
                    return
                } catch (e: Exception) {
                    if (e.isServerUnreachable()) {
                        AlertProcessor.processFailureWithNotifier(
                            prefs = prefs,
                            error = e,
                            threshold = 1,
                            env = env,
                            notifyFn = notifyFn,
                        )
                    }
                    return
                }
            }
            AlertProcessor.processSuccessWithNotifier(prefs, snapshot, notifyFn)
        }

        fun schedule(ctx: Context) {
            val prefs = AppPrefs(ctx)
            val wm = WorkManager.getInstance(ctx)
            if (!prefs.backgroundEnabled) {
                wm.cancelUniqueWork(WORK_NAME)
                return
            }
            val request = PeriodicWorkRequestBuilder<MonitorWorker>(
                prefs.backgroundIntervalMin.toLong(), TimeUnit.MINUTES
            ).setConstraints(
                Constraints.Builder().setRequiredNetworkType(NetworkType.CONNECTED).build()
            ).build()
            wm.enqueueUniquePeriodicWork(WORK_NAME, ExistingPeriodicWorkPolicy.UPDATE, request)
        }

        fun cancel(ctx: Context) = WorkManager.getInstance(ctx).cancelUniqueWork(WORK_NAME)
    }
}
