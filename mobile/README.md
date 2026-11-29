# Córtex Monitor — App Android (v1.1.0)

App Android **somente leitura** para monitorar o Córtex IA (`v0.3.0`): painel institucional em tempo real,
monitoramento simultâneo em segundo plano de **Produção (`:8000`)** e **Homologação (`:9001`)**,
token dedicado `ctx_mob_...` compatível com **2FA TOTP** sem bloqueio de conta, seletor multi-carteiras,
termômetro fiscal PF (`R$ 20.000/mês`), saúde do motor/VPS e alertas push.

## Instalação

1. Copie `releases/CortexMonitor_v1.1.0.apk` para o celular (Android 8.0+).
2. Abra o arquivo e permita instalar apps de fontes desconhecidas quando o Android solicitar.
3. Selecione o ambiente (**Produção `:8000`** ou **Homologação `:9001`**), confirme o endereço do servidor e entre com seu usuário, senha e 2FA (quando habilitado).
4. Permita as notificações e libere o app da otimização de bateria para alertas em segundo plano.

## Recursos v1.1.0

- **Token Mobile Somente-Leitura (`ctx_mob_...`)**: sem armazenar senha em disco, sem risco de bloqueio de conta por 5 tentativas em segundo plano e compatível 24/7 com contas protegidas por 2FA TOTP sem derrubar sessões Web.
- **Monitoramento Dual-Environment em Segundo Plano**: o `MonitorWorker` verifica todos os ambientes autenticados iniciando sempre por **Produção (`:8000`)**, com polling leve (`passive=1` e `mode=daily`) e guarda contra cruzamento de ambiente (`EnvironmentMismatchException`).
- **Isolamento Criptográfico por Ambiente**: chaves independentes no Android Keystore (`cortex_monitor_key_prod` e `cortex_monitor_key_homolog`) e proteção contra extração (`data_extraction_rules.xml`).
- **Precisão Contábil, Termômetro Fiscal PF e Telemetria VPS**: uso de `realized_pnl` e `fee` oficiais do servidor com badge `DAY TRADE`, card de isenção mensal `R$ 20.000/mês`, card de saúde `CPU / RAM / Disco / BOVA11`, `PullToRefreshBox` e minificação R8 (`assembleRelease`).

## Build

```powershell
cd mobile
.\gradlew.bat testDebugUnitTest assembleRelease lintVitalRelease --no-daemon
```
