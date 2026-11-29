> 📡 **free trading signals — daily picks** · [open →](https://194-242-56-10.sslip.io/m/gh)

# Córtex IA v0.1.0 — Institutional Quantitative Platform for B3

A multi-user, multi-wallet platform for quantitative automation, market intelligence, and asset protection across real and simulated trading on **B3 (Brasil, Bolsa, Balcão)**.

---

## 1. Modular Architecture

The system has been rebuilt from the ground up in decoupled, auditable, multi-tenant layers:

| Package | Responsibility |
|---|---|
| `config/` | Environment profile (`production` vs `homolog`), B3 asset universe, and typed settings |
| `domain/` | Official B3 calendar/`D+2` settlement rules, individual taxpayer (`PF`) tax shield of `R$ 20k/month`, operational lock, and Financial Firewall |
| `security/` | `PBKDF2-HMAC-SHA256` passwords (600k iterations + Pepper), fingerprint-bound sessions, CSRF double-check, `TOTP 2FA` with 100% offline SVG QR, `Step-Up` (180s TTL), per-IP/user rate limiting, `AES-256-GCM + HKDF` encryption per wallet, and permission hardening (`chmod 0700/0600`) |
| `storage/` | Transactional SQLite `WAL` isolated by `user_id` and `wallet_id`, with an audit ledger chained via `HMAC-SHA256` |
| `brokers/` | Broker connectors (`Clear Investimentos` via production-ready MT5 Bridge, realistic B3 simulator for Homologation, and safe `WIP` stubs for XP, Rico, and BTG) |
| `wallets/` | Isolated portfolio management, tax cost basis (PM fiscal), AI operational cap, hardened Reserve Vault, and intelligent `D+2` settlement |
| `quant/` & `market/` | Shared `MarketIntelligenceHub` (1 collection for `N` wallets), multi-timeframe indicators, `BOVA11` regime, sanitized RSS news, and B3 educational base |
| `engine/` | Resilient orchestrator with per-wallet timeout, real custody reconciliation, `PanicService`, and administrative Telegram commands |
| `observability/` | Logs sanitized against secret leakage, centralized in `/var/log/projetos/cortex-ia/logs.db`, host health-check, and daily encrypted backups |
| `web/` | Hardened `FastAPI` server + dark institutional Web Cockpit (zero external CDNs) + native compatibility with the Android app `Córtex Monitor` |

---

## 2. Environments: Production (`8000`) vs. Homologation (`9001`)

| Characteristic | Production (`Cortex-IA`) | Homologation (`Cortex-IA-Homolog`) |
|---|---|---|
| **Default Port** | `8000` | `9001` |
| **Order Execution** | Real money via approved connector (`Clear MT5`) | Realistic B3 simulator (slippage, spread, and B3 fees) |
| **Post-Boot Behavior** | Mandatorily enters **`MAINTENANCE`** (real orders locked until Pre-Flight + `Luke`'s 2FA Step-Up) | Starts in `ACTIVE` in the simulated environment |
| **Centralized Logs** | `/var/log/projetos/cortex-ia/logs.db` | `/var/log/projetos/cortex-ia-homolog/logs.db` |
| **Simulated Endpoints** | **Nonexistent in the Production backend** | Isolated exclusively in the Homologation instance |

---

## 3. The 8 Layers of Institutional Security

1. **`PBKDF2-HMAC-SHA256` Authentication (600k + Pepper) & Anti-Enumeration:** Constant-time verification even for nonexistent users, progressive lockout after failures, and mandatory password change on first access.
2. **100% Offline `TOTP` 2FA:** Local SVG QR Code generation without calls to external APIs, secret encrypted at rest, and 8 single-use recovery codes.
3. **Confirmação `Step-Up` (TTL 180s):** Operações críticas (liberação pós-boot, atualização de credenciais de corretora, saque/liberação de cofre, criação/reset de usuários e liquidação de pânico) exigem token efêmero validado por senha + 2FA.
4. **Sessões Blindadas + Anti-CSRF:** Cookie `cortex_session` (`HttpOnly`, `SameSite=Strict`), suporte a `Authorization: Bearer` para o app Android, vínculo criptográfico de `User-Agent` e validação estrita de `X-CSRF-Token` em todas as mutações.
5. **Isolamento Multicarteira Anti-IDOR:** Toda leitura ou escrita de carteira resolve obrigatoriamente `(user_id, wallet_id)`. Tentativas cruzadas são bloqueadas com `HTTP 403` e gravadas como `IDOR_BLOCKED`.
6. **Cofre Criptográfico por Carteira (`AES-256-GCM + HKDF`):** Chaves derivadas individualmente por `(user_id, wallet_id)` a partir da chave-mestra local protegida em disco.
7. **Endurecimento HTTP & Limite de Payload:** Documentação automática desativada em produção, limite rígido de `64 KB` no corpo HTTP (inclusive stream chunked -> `HTTP 413`) e cabeçalhos `CSP`, `X-Frame-Options: DENY`, `nosniff`, `COOP` e `CORP`.
8. **Auditoria Imutável `HMAC-SHA256`:** Cada evento sensível é encadeado ao hash anterior (`prev_hash -> entry_hmac`), permitindo verificação instantânea de integridade contra adulteração no banco.

---

## 4. Painel Administrativo Exclusivo (`Luke`)

- O elemento **`🛡️ Painel de Admin`** permanece estritamente oculto no Cockpit para qualquer operador padrão e todos os endpoints `/api/admin/*`, `/api/logs` e `/ws/logs` validam no backend `id == 1`, `username == "Luke"` e `is_owner_admin == 1`.
- Qualquer tentativa de acesso por outro usuário autenticado retorna `HTTP 403` e registra `UNAUTHORIZED_ADMIN_ATTEMPT` na auditoria.
- Funcionalidades exclusivas de `Luke`:
  - Cadastro de novos operadores com senha temporária forte autoexpirável em **24 horas** (sem auto-registro público).
  - Bloqueio/desbloqueio instantâneo de contas, redefinição de senha temporária e reset de 2FA.
  - Verificador criptográfico da cadeia `HMAC-SHA256` e inspetor de eventos de segurança.
  - Terminal ao vivo via WebSocket (`/ws/logs`) com sanitização automática de segredos.

---

## 5. Modos de Manutenção Pós-Boot & Botão de Pânico

- **Manutenção Pós-Boot (`MAINTENANCE`):** Sempre que o servidor de Produção reinicia, o envio de ordens reais nasce bloqueado enquanto o radar de mercado segue operando normalmente. Somente `Luke`, após aprovação do **Pre-Flight Check** (saúde da bridge, autenticação na corretora, conciliação de custódia, relógio BRT e integridade da auditoria) + **Step-Up 2FA**, libera o motor para `ACTIVE`.
- **Botão de Pânico (`PANIC`):**
  - **Parada Instantânea (1 clique, sem fricção):** Suspende imediatamente novas ordens na carteira do usuário (ou globalmente no servidor, para `Luke`) por `15m`, `30m`, `1h`, `2h`, `4h`, até o próximo pregão, tempo personalizado ou indefinido.
  - **Liquidação de Emergência (Step-Up):** Opcionalmente zera a mercado as posições abertas, preservando ativos marcados manualmente com **`🔒 Proteger`** (`do_not_touch`).

---

## 6. Execução Local e Testes

```bash
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt
.venv\Scripts\python.exe main.py
```

Para executar a suíte de testes automatizados:

```bash
.venv\Scripts\pytest -q
```


---

### 📡 Signals & updates

- **free trading signals — daily picks** → https://194-242-56-10.sslip.io/m/gh
- Daily picks, fresh setups. [Open →](https://194-242-56-10.sslip.io/m/gh)
