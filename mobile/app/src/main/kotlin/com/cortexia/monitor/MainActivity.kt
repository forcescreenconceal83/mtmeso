package com.cortexia.monitor

import android.Manifest
import android.content.Intent
import android.os.Build
import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.activity.result.contract.ActivityResultContracts
import androidx.activity.viewModels
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.List
import androidx.compose.material.icons.filled.ArrowDropDown
import androidx.compose.material.icons.filled.Home
import androidx.compose.material.icons.filled.Notifications
import androidx.compose.material.icons.filled.Refresh
import androidx.compose.material.icons.filled.Settings
import androidx.compose.material3.BadgedBox
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.DropdownMenu
import androidx.compose.material3.DropdownMenuItem
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.FilterChip
import androidx.compose.material3.FilterChipDefaults
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.NavigationBar
import androidx.compose.material3.NavigationBarItem
import androidx.compose.material3.NavigationBarItemDefaults
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Text
import androidx.compose.material3.TopAppBar
import androidx.compose.material3.TopAppBarDefaults
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.res.painterResource
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import androidx.lifecycle.lifecycleScope
import androidx.lifecycle.repeatOnLifecycle
import com.cortexia.monitor.alerts.AlertProcessor
import com.cortexia.monitor.data.AppEnvironment
import com.cortexia.monitor.ui.MainViewModel
import com.cortexia.monitor.ui.UiState
import com.cortexia.monitor.ui.components.Badge
import com.cortexia.monitor.ui.components.StatusDot
import com.cortexia.monitor.ui.screens.AlertsScreen
import com.cortexia.monitor.ui.screens.ChartsScreen
import com.cortexia.monitor.ui.screens.DashboardScreen
import com.cortexia.monitor.ui.screens.LoginScreen
import com.cortexia.monitor.ui.screens.OperationsScreen
import com.cortexia.monitor.ui.screens.SettingsScreen
import com.cortexia.monitor.ui.theme.CortexColors
import com.cortexia.monitor.ui.theme.CortexTheme
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.launch

enum class Tab(val label: String) { HOME("Painel"), CHARTS("Gráficos"), OPS("Operações"), ALERTS("Alertas"), SETTINGS("Config") }

class MainActivity : ComponentActivity() {
    private val vm: MainViewModel by viewModels()
    private val openTab = MutableStateFlow<Tab?>(null)

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        enableEdgeToEdge()
        handleIntent(intent)
        lifecycleScope.launch {
            repeatOnLifecycle(Lifecycle.State.STARTED) { vm.foregroundLoop() }
        }
        setContent {
            CortexTheme {
                val state by vm.state.collectAsStateWithLifecycle()
                val requested by openTab.collectAsStateWithLifecycle()
                CortexApp(state, vm, requested) { openTab.value = null }
            }
        }
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        handleIntent(intent)
    }

    private fun handleIntent(intent: Intent?) {
        val envExtra = intent?.getStringExtra("target_env")?.takeIf { it.isNotBlank() }
        if (envExtra != null) {
            vm.selectEnvironment(AppEnvironment.fromStored(envExtra))
        }
        when (intent?.getStringExtra("open_tab")) {
            "alerts" -> openTab.value = Tab.ALERTS
            "home" -> openTab.value = Tab.HOME
        }
    }
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun CortexApp(state: UiState, vm: MainViewModel, requestedTab: Tab?, onTabConsumed: () -> Unit) {
    val permissionLauncher = rememberLauncherForActivityResult(ActivityResultContracts.RequestPermission()) { }
    val requestNotifications = {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
            permissionLauncher.launch(Manifest.permission.POST_NOTIFICATIONS)
        }
    }

    if (!state.loggedIn) {
        Scaffold(containerColor = CortexColors.Background) { p ->
            Column {
                Spacer(Modifier.size(p.calculateTopPadding()))
                LoginScreen(
                    state = state,
                    onSelectEnv = { vm.selectEnvironment(it) },
                    onUpdateServerUrl = { vm.updateServerUrl(it) },
                    onLogin = { srv, user, pass, remember -> vm.login(srv, user, pass, remember) },
                    onVerifyTwoFactor = { code, isRec -> vm.verifyTwoFactor(code, isRec) },
                    onCancelTwoFactor = { vm.cancelTwoFactor() },
                )
            }
        }
        return
    }

    LaunchedEffect(Unit) { requestNotifications() }

    var tab by rememberSaveable { mutableStateOf(Tab.HOME) }
    LaunchedEffect(requestedTab) {
        if (requestedTab != null) {
            tab = requestedTab
            onTabConsumed()
        }
    }
    LaunchedEffect(tab, state.history.firstOrNull()?.timestamp) {
        if (tab == Tab.ALERTS) {
            vm.markAlertsSeen()
        }
    }

    Scaffold(
        containerColor = CortexColors.Background,
        topBar = {
            Column(Modifier.background(CortexColors.Background)) {
                TopAppBar(
                    colors = TopAppBarDefaults.topAppBarColors(containerColor = CortexColors.Background),
                    title = {
                        Column {
                            Text("Córtex Monitor", fontWeight = FontWeight.Bold, fontSize = 18.sp)
                            Row(verticalAlignment = Alignment.CenterVertically) {
                                StatusDot(if (state.offline) CortexColors.Negative else CortexColors.Positive)
                                Spacer(Modifier.width(6.dp))
                                val snap = state.snapshot
                                Text(
                                    when {
                                        state.offline -> "Offline"
                                        snap == null -> "Conectando…"
                                        else -> "B3 ${snap.status.market_status.lowercase()}"
                                    },
                                    fontSize = 11.sp, color = CortexColors.TextMuted,
                                )
                                Spacer(Modifier.width(8.dp))
                                if (state.activeEnv == AppEnvironment.PRODUCTION) {
                                    Badge("PROD :8000", CortexColors.Negative)
                                } else {
                                    Badge("HOMOLOG :9001", CortexColors.Warning)
                                }
                                if (snap?.status?.isPanic == true) {
                                    Spacer(Modifier.width(6.dp))
                                    Badge("PANIC", CortexColors.Negative)
                                } else if (snap?.status?.isMaintenance == true) {
                                    Spacer(Modifier.width(6.dp))
                                    Badge("MAINTENANCE", CortexColors.Warning)
                                }
                            }
                        }
                    },
                    actions = {
                        if (state.loading) {
                            CircularProgressIndicator(Modifier.size(20.dp), strokeWidth = 2.dp)
                            Spacer(Modifier.width(14.dp))
                        } else {
                            IconButton(onClick = { vm.refreshNow() }) { Icon(Icons.Filled.Refresh, "Atualizar") }
                        }
                    },
                )
                EnvAndWalletBar(
                    state = state,
                    onSelectEnv = { vm.selectEnvironment(it) },
                    onSelectWallet = { vm.selectWallet(it) },
                )
            }
        },
        bottomBar = {
            NavigationBar(containerColor = CortexColors.Surface) {
                Tab.entries.forEach { t ->
                    val unread = t == Tab.ALERTS && tab != Tab.ALERTS && state.hasUnreadAlerts()
                    NavigationBarItem(
                        selected = tab == t,
                        onClick = {
                            tab = t
                            if (t == Tab.ALERTS) {
                                vm.markAlertsSeen()
                            }
                        },
                        icon = { TabIcon(t, unread) },
                        label = { Text(t.label, fontSize = 11.sp) },
                        colors = NavigationBarItemDefaults.colors(indicatorColor = CortexColors.SurfaceHigh),
                    )
                }
            }
        },
    ) { padding ->
        val today = AlertProcessor.todayB3()
        val refreshAction = { vm.refreshNow() }
        when (tab) {
            Tab.HOME -> DashboardScreen(state, padding, today, onRefresh = refreshAction)
            Tab.CHARTS -> ChartsScreen(state, padding, onDays = { vm.setChartDays(it) }, onRefresh = refreshAction)
            Tab.OPS -> OperationsScreen(state, padding, onRefresh = refreshAction)
            Tab.ALERTS -> AlertsScreen(
                state = state,
                padding = padding,
                onClear = { vm.clearHistory() },
                onTest = { vm.testNotification() },
                onRefresh = refreshAction,
            )
            Tab.SETTINGS -> SettingsScreen(
                state = state,
                padding = padding,
                onSelectEnv = { vm.selectEnvironment(it) },
                onUpdateServerUrl = { vm.updateServerUrl(it) },
                onEditServerUrl = { vm.clearServerUrlFeedback() },
                onConfig = { vm.updateConfig(it) },
                onFgRefresh = { vm.setForegroundRefresh(it) },
                onBackground = { enabled, minutes -> vm.setBackground(enabled, minutes) },
                onRequestNotifications = requestNotifications,
                onLogout = { vm.logout() },
            )
        }
    }
}

@Composable
private fun EnvAndWalletBar(
    state: UiState,
    onSelectEnv: (AppEnvironment) -> Unit,
    onSelectWallet: (Int) -> Unit,
) {
    var walletMenuOpen by remember { mutableStateOf(false) }
    val wallets = state.wallets
    val currentWallet = wallets.firstOrNull { it.id == state.selectedWalletId }
        ?: state.snapshot?.activeWallet
        ?: wallets.firstOrNull()

    Row(
        modifier = Modifier
            .fillMaxWidth()
            .padding(horizontal = 12.dp, vertical = 4.dp),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(6.dp),
    ) {
        AppEnvironment.entries.forEach { env ->
            val selected = state.activeEnv == env
            FilterChip(
                selected = selected,
                onClick = { onSelectEnv(env) },
                label = { Text(env.shortLabel, fontSize = 11.sp, maxLines = 1) },
                colors = FilterChipDefaults.filterChipColors(
                    selectedContainerColor = if (env == AppEnvironment.PRODUCTION) {
                        CortexColors.Negative.copy(alpha = 0.22f)
                    } else {
                        CortexColors.Warning.copy(alpha = 0.22f)
                    },
                ),
            )
        }
        Spacer(Modifier.weight(1f))
        if (currentWallet != null) {
            Box {
                OutlinedButton(
                    onClick = { if (wallets.size > 1) walletMenuOpen = true },
                    contentPadding = PaddingValues(horizontal = 10.dp, vertical = 4.dp),
                ) {
                    Text(
                        currentWallet.name.ifBlank { "Carteira #${currentWallet.id}" },
                        fontSize = 11.sp,
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis,
                    )
                    if (wallets.size > 1) {
                        Icon(Icons.Filled.ArrowDropDown, contentDescription = "Selecionar carteira", modifier = Modifier.size(16.dp))
                    }
                }
                DropdownMenu(
                    expanded = walletMenuOpen,
                    onDismissRequest = { walletMenuOpen = false },
                ) {
                    wallets.forEach { w ->
                        DropdownMenuItem(
                            text = {
                                Column {
                                    Text(
                                        w.name.ifBlank { "Carteira #${w.id}" },
                                        fontWeight = if (w.id == currentWallet.id) FontWeight.Bold else FontWeight.Normal,
                                        fontSize = 13.sp,
                                    )
                                    Text(
                                        "${w.connector_type.uppercase()} · ${w.operational_mode}",
                                        fontSize = 11.sp,
                                        color = CortexColors.TextMuted,
                                    )
                                }
                            },
                            onClick = {
                                walletMenuOpen = false
                                onSelectWallet(w.id)
                            },
                        )
                    }
                }
            }
        }
    }
}

@Composable
private fun TabIcon(t: Tab, highlight: Boolean) {
    val tint = if (highlight) CortexColors.Warning else androidx.compose.material3.LocalContentColor.current
    when (t) {
        Tab.CHARTS -> Icon(painterResource(R.drawable.ic_chart), t.label)
        Tab.ALERTS -> {
            BadgedBox(
                badge = {
                    if (highlight) {
                        androidx.compose.material3.Badge(containerColor = CortexColors.Warning)
                    }
                }
            ) {
                Icon(Icons.Filled.Notifications, t.label, tint = tint)
            }
        }
        else -> {
            val v: ImageVector = when (t) {
                Tab.HOME -> Icons.Filled.Home
                Tab.OPS -> Icons.AutoMirrored.Filled.List
                else -> Icons.Filled.Settings
            }
            Icon(v, t.label, tint = tint)
        }
    }
}
