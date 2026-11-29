package com.cortexia.monitor.ui.screens

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Lock
import androidx.compose.material3.Button
import androidx.compose.material3.Checkbox
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.FilterChip
import androidx.compose.material3.FilterChipDefaults
import androidx.compose.material3.Icon
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.cortexia.monitor.BuildConfig
import com.cortexia.monitor.data.AppEnvironment
import com.cortexia.monitor.ui.UiState
import com.cortexia.monitor.ui.theme.CortexColors

@Composable
fun LoginScreen(
    state: UiState,
    onSelectEnv: (AppEnvironment) -> Unit,
    onUpdateServerUrl: (String) -> Unit,
    onLogin: (String, String, String, Boolean) -> Unit,
    onVerifyTwoFactor: (String, Boolean) -> Unit,
    onCancelTwoFactor: () -> Unit,
) {
    var serverUrl by rememberSaveable(state.activeEnv, state.serverUrl) { mutableStateOf(state.serverUrl) }
    var showServerField by rememberSaveable { mutableStateOf(state.serverUrl.isBlank()) }
    var user by rememberSaveable(state.activeEnv) { mutableStateOf(state.username) }
    var pass by remember(state.activeEnv) { mutableStateOf("") }
    var rememberPref by rememberSaveable(state.activeEnv) { mutableStateOf(state.remember) }

    var useRecoveryCode by rememberSaveable { mutableStateOf(false) }
    var twoFactorCode by rememberSaveable(state.totpRequired, useRecoveryCode) { mutableStateOf("") }

    LaunchedEffect(state.serverUrl) {
        if (state.serverUrl.isNotBlank() && serverUrl.isBlank()) {
            serverUrl = state.serverUrl
        }
    }

    Column(
        Modifier
            .fillMaxSize()
            .verticalScroll(rememberScrollState())
            .imePadding()
            .padding(24.dp),
        verticalArrangement = Arrangement.Center,
        horizontalAlignment = Alignment.CenterHorizontally,
    ) {
        Spacer(Modifier.height(36.dp))
        Icon(Icons.Filled.Lock, null, tint = CortexColors.Primary, modifier = Modifier.size(48.dp))
        Spacer(Modifier.height(12.dp))
        Text("Córtex Monitor", fontSize = 26.sp, fontWeight = FontWeight.Bold)
        Text("Monitoramento do Córtex IA", color = CortexColors.TextMuted, fontSize = 14.sp)
        Spacer(Modifier.height(18.dp))

        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            AppEnvironment.entries.forEach { env ->
                FilterChip(
                    selected = state.activeEnv == env,
                    onClick = { onSelectEnv(env) },
                    enabled = !state.loginInProgress && !state.totpRequired,
                    label = { Text(env.shortLabel, fontSize = 12.sp) },
                    colors = FilterChipDefaults.filterChipColors(
                        selectedContainerColor = if (env == AppEnvironment.PRODUCTION) {
                            CortexColors.Negative.copy(alpha = 0.24f)
                        } else {
                            CortexColors.Warning.copy(alpha = 0.24f)
                        },
                    ),
                )
            }
        }
        Spacer(Modifier.height(14.dp))

        if (state.totpRequired) {
            Text(
                "Verificação em Duas Etapas (2FA)",
                fontSize = 17.sp,
                fontWeight = FontWeight.SemiBold,
                color = CortexColors.Primary,
            )
            Spacer(Modifier.height(6.dp))
            Text(
                state.totpPromptMessage ?: "Informe o código de 6 dígitos do autenticador ou um código de recuperação.",
                fontSize = 13.sp,
                color = CortexColors.TextMuted,
            )
            Spacer(Modifier.height(12.dp))
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                FilterChip(
                    selected = !useRecoveryCode,
                    onClick = { useRecoveryCode = false },
                    label = { Text("Autenticador (TOTP)") },
                )
                FilterChip(
                    selected = useRecoveryCode,
                    onClick = { useRecoveryCode = true },
                    label = { Text("Código de recuperação") },
                )
            }
            Spacer(Modifier.height(10.dp))
            OutlinedTextField(
                value = twoFactorCode,
                onValueChange = { raw ->
                    twoFactorCode = if (useRecoveryCode) {
                        raw.uppercase().take(24)
                    } else {
                        raw.filter { it.isDigit() }.take(6)
                    }
                },
                label = {
                    Text(if (useRecoveryCode) "Código de recuperação" else "Código 2FA (6 dígitos)")
                },
                singleLine = true,
                keyboardOptions = KeyboardOptions(
                    keyboardType = if (useRecoveryCode) KeyboardType.Ascii else KeyboardType.NumberPassword,
                ),
                modifier = Modifier.fillMaxWidth(),
            )
            if (state.loginError != null) {
                Spacer(Modifier.height(8.dp))
                Text(state.loginError, color = CortexColors.Negative, fontSize = 13.sp)
            }
            Spacer(Modifier.height(16.dp))
            val validCode = if (useRecoveryCode) twoFactorCode.trim().length >= 6 else twoFactorCode.length == 6
            Button(
                onClick = { onVerifyTwoFactor(twoFactorCode, useRecoveryCode) },
                enabled = !state.loginInProgress && validCode,
                modifier = Modifier.fillMaxWidth().height(48.dp),
            ) {
                if (state.loginInProgress) CircularProgressIndicator(Modifier.size(20.dp), strokeWidth = 2.dp)
                else Text("Confirmar 2FA")
            }
            Spacer(Modifier.height(8.dp))
            OutlinedButton(
                onClick = onCancelTwoFactor,
                enabled = !state.loginInProgress,
                modifier = Modifier.fillMaxWidth(),
            ) {
                Text("Voltar")
            }
        } else {
            if (showServerField || serverUrl.isBlank()) {
                OutlinedTextField(
                    value = serverUrl,
                    onValueChange = { serverUrl = it },
                    label = { Text("Servidor (${state.activeEnv.shortLabel})") },
                    placeholder = { Text("http://meu-servidor:${state.activeEnv.defaultPort}") },
                    singleLine = true,
                    keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Uri),
                    modifier = Modifier.fillMaxWidth(),
                )
                Spacer(Modifier.height(10.dp))
            } else {
                TextButton(onClick = { showServerField = true }) {
                    Text("Servidor: $serverUrl (alterar)", fontSize = 12.sp, color = CortexColors.TextMuted)
                }
            }

            OutlinedTextField(
                value = user,
                onValueChange = { user = it },
                label = { Text("Usuário") },
                singleLine = true,
                modifier = Modifier.fillMaxWidth(),
            )
            Spacer(Modifier.height(10.dp))
            OutlinedTextField(
                value = pass,
                onValueChange = { pass = it },
                label = { Text("Senha") },
                singleLine = true,
                modifier = Modifier.fillMaxWidth(),
                visualTransformation = PasswordVisualTransformation(),
                keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Password),
            )
            Spacer(Modifier.height(6.dp))
            Row(verticalAlignment = Alignment.CenterVertically, modifier = Modifier.fillMaxWidth()) {
                Checkbox(checked = rememberPref, onCheckedChange = { rememberPref = it })
                Column {
                    Text("Manter conectado", fontSize = 14.sp)
                    Text(
                        "Guarda token somente-leitura cifrado (Android Keystore) para alertas 24/7 sem armazenar senha.",
                        fontSize = 11.sp, color = CortexColors.TextMuted,
                    )
                }
            }
            if (state.loginError != null) {
                Spacer(Modifier.height(8.dp))
                Text(state.loginError, color = CortexColors.Negative, fontSize = 13.sp)
            }
            Spacer(Modifier.height(16.dp))
            Button(
                onClick = {
                    val submittedPass = pass
                    pass = ""
                    onLogin(serverUrl, user, submittedPass, rememberPref)
                },
                enabled = !state.loginInProgress && user.isNotBlank() && pass.isNotBlank() && serverUrl.isNotBlank(),
                modifier = Modifier.fillMaxWidth().height(48.dp),
            ) {
                if (state.loginInProgress) CircularProgressIndicator(Modifier.size(20.dp), strokeWidth = 2.dp)
                else Text("Entrar em ${state.activeEnv.shortLabel}")
            }
        }

        Spacer(Modifier.height(20.dp))
        Text(
            "Acesso somente leitura. Primeiro acesso pendente deve ser concluído no Cockpit Web.",
            fontSize = 11.sp, color = CortexColors.TextMuted,
        )
        Text("v${BuildConfig.VERSION_NAME}", fontSize = 11.sp, color = CortexColors.TextMuted)
    }
}
