(function () {
  "use strict";

  const CARD_TIPS = {
    "ov-operational-equity": {
      title: "Patrimônio Operacional",
      what: "Soma do Caixa Livre com o valor de mercado atual das ações, ETFs, FIIs e BDRs abertos (excluindo o Cofre Protegido).",
      does: "Serve de base financeira ativa para o cálculo de limites de exposição e desempenho operacional da carteira.",
      impact: "Sobe ou cai conforme a cotação dos ativos na B3; reduz quando você transfere recursos para o Cofre ou realiza saques."
    },
    "ov-free-cash": {
      title: "Saldo Livre & Poder de Compra da IA",
      what: "Mostra o dinheiro livre em conta e, no subtítulo, o Teto IA configurado junto ao valor efetivamente livre para novas compras.",
      does: "Determina quanto o motor quantitativo pode utilizar na próxima entrada automática.",
      impact: "Se 'Livre p/ IA' estiver em R$ 0,00, toda a cota autorizada já está alocada em ativos ou o Teto IA está zerado, bloqueando novas compras."
    },
    "ov-vault-cash": {
      title: "Cofre Protegido",
      what: "Reserva financeira isolada dentro da carteira e blindada contra qualquer ordem automática de compra.",
      does: "Preserva lucros realizados, reserva de emergência ou saldo separado para resgate futuro.",
      impact: "Aumentar o Cofre reduz o caixa disponível para o robô operar; liberar recursos do Cofre devolve liquidez ao Caixa Livre."
    },
    "ov-unrealized-pnl": {
      title: "PnL Não Realizado & Acumulado",
      what: "Resultado latente (lucro ou prejuízo aberto) das posições em carteira marcadas a mercado, mais o lucro/prejuízo já realizado no histórico.",
      does: "Compara em tempo real o preço atual na B3 contra o preço médio ponderado de entrada de cada ativo.",
      impact: "Oscila a cada atualização de cotação e só se transforma em lucro/prejuízo definitivo (e base fiscal) quando ocorre a venda."
    },
    "ov-win-rate": {
      title: "Win Rate & Total de Execuções",
      what: "Percentual de vendas encerradas com lucro líquido positivo (já descontando taxas B3) sobre o total de trades fechados.",
      does: "Mede a assertividade estatística da estratégia combinada à disciplina de stop-loss e trailing stop.",
      impact: "Altera a cada venda realizada; em estratégias seguidores de tendência, ganhos médios maiores que perdas compensam oscilações na taxa de acerto."
    },
    "ov-tax-20k": {
      title: "Termômetro Fiscal PF (Isenção R$ 20.000/mês)",
      what: "Soma bruta consolidada por CPF das vendas mensais de ações à vista sujeitas à regra de isenção de IR Pessoa Física em Swing Trade na B3.",
      does: "Acompanha o limite legal de R$ 20.000,00/mês (com trava preventiva em R$ 19.500,00 quando o Escudo PF está ativo).",
      impact: "Ultrapassar R$ 20 mil em vendas brutas de ações no mesmo mês tributa todo o lucro mensal de Swing Trade em 15% via DARF (ETFs, Units, FIIs e BDRs seguem regras próprias)."
    },
    "ov-equity-chart": {
      title: "Curva de Patrimônio Multi-Horizonte & Benchmark CDI",
      what: "Gráfico histórico e intradia da evolução patrimonial consolidada (Caixa Livre + Custódia + Cofre) da carteira selecionada.",
      does: "Permite alternar entre Hoje (intradia HH:MM), 30D, 90D, 1A e Tudo, sobrepondo a curva composta de 100% do CDI.",
      impact: "Trocar a carteira ativa ou o horizonte recarrega imediatamente a curva isolada correspondente sem misturar sessões."
    },
    "ov-positions-panel": {
      title: "Custódia Aberta & Controles Táticos (🔒 • 🎯 • 💸)",
      what: "Lista todas as posições compradas atualmente na carteira com preço médio, stop-loss ativo e resultado individual.",
      does: "Oferece controles táticos imediatos: '🔒 Proteger' (do_not_touch), '🎯 Stop' (ajuste fino de Stop-Loss) e '💸 Vender' (liquidação parcial ou total com Step-Up).",
      impact: "Ativar '🔒 Proteger' bloqueia vendas automáticas da IA; '🎯 Stop' e '💸 Vender' exigem confirmação Step-Up e exibem alertas tributários preventivos."
    },
    "ov-decisions-panel": {
      title: "Últimas Decisões Quantitativas da IA",
      what: "Registro em tempo real das avaliações técnicas, de sentimento e do firewall de risco feitas pelo motor.",
      does: "Exibe por que o robô decidiu COMPRAR (BUY), VENDER (SELL) ou AGUARDAR (HOLD) em cada papel analisado.",
      impact: "Ajuda a auditar vetos de risco, filtros de abertura ou falta de saldo/teto antes de alterar parâmetros."
    },
    "ov-trades-panel": {
      title: "Últimas Ordens Executadas",
      what: "Livro de execuções confirmadas (compras e vendas) com quantidade, preço efetivo e PnL líquido realizado.",
      does: "Documenta cada operação enviada à corretora (em Produção) ou ao simulador B3 (em Homologação).",
      impact: "Toda venda registrada aqui alimenta automaticamente o cálculo de liquidação D+2, Win Rate e apuração fiscal."
    },
    "mkt-session-cooldown": {
      title: "Sessão Oficial B3 & Cooldown de Abertura",
      what: "Indica se o pregão da B3 está aberto no horário regular (ajustado inclusive ao DST de NY) e se a guarda inicial de 15 minutos está ativa.",
      does: "Bloqueia compras automáticas fora do horário regular ou durante a turbulência de spreads logo após o leilão das 10h.",
      impact: "Quando fechado ou em cooldown, novas compras ficam retidas automaticamente para evitar execuções com spread distorcido."
    },
    "mkt-regime-bova11": {
      title: "Regime Macro Sistêmico (BOVA11)",
      what: "Monitoramento direcional do índice Ibovespa via ETF BOVA11 em tempo real e diário.",
      does: "Aciona automaticamente o 'Veto Bearish' quando o mercado brasileiro sofre queda sistêmica aguda.",
      impact: "Com o Veto Bearish ativo, o motor suspende novas compras para preservar caixa, mantendo ativos apenas stop-loss e saídas defensivas."
    },
    "mkt-engine-health": {
      title: "Saúde do Motor & Market Intelligence Hub",
      what: "Indicador de uso de CPU, RAM e tempo de processamento do ciclo compartilhado de leitura da B3.",
      does: "Garante que todas as carteiras recebam indicadores frescos dentro da janela do Stale Quote Guard.",
      impact: "Se houver lentidão extrema ou cotação defasada, o guardião de cotação trava ordens preventivamente até normalizar."
    },
    "mkt-homolog-backtest": {
      title: "Bancada Visual de Backtest Quantitativo B3 (Homologação)",
      what: "Simulador histórico exclusivo de Homologação para testar o motor Córtex IA sobre velas diárias reais da B3.",
      does: "Executa entradas, stops, trailing stops, fracionamento B3 e emolumentos, comparando o resultado líquido contra o CDI.",
      impact: "Roda 100% em memória isolada sem alterar o saldo nem as posições da sua carteira simulada atual."
    },
    "bt-kpi-return": {
      title: "Backtest: Retorno Líquido da Estratégia",
      what: "Variação percentual acumulada entre o capital inicial simulado e o patrimônio final após descontar taxas B3.",
      does: "Mede a geração total de valor da estratégia quantitativa no ativo e janela histórica escolhidos.",
      impact: "Valores positivos acima do CDI demonstram ganho real de eficiência frente à renda fixa."
    },
    "bt-kpi-cdi": {
      title: "Backtest: Benchmark CDI & Alpha",
      what: "Rentabilidade acumulada de 100% do CDI no mesmo intervalo de dias úteis da simulação.",
      does: "Calcula no subtítulo o Alpha (excesso de retorno da estratégia sobre a taxa livre de risco brasileira).",
      impact: "Serve como régua institucional mínima para validar se vale operar o ativo com aquele perfil de capital."
    },
    "bt-kpi-sharpe": {
      title: "Backtest: Índice de Sharpe & Sortino",
      what: "Relação risco-retorno anualizada (base 252 pregões) da curva simulada no período.",
      does: "Pondera o ganho obtido contra a volatilidade total (Sharpe) e contra quedas negativas (Sortino).",
      impact: "Ajuda a identificar papéis com tendência limpa e menor ruído para alocar no portfólio."
    },
    "bt-kpi-drawdown": {
      title: "Backtest: Max Drawdown & Profit Factor",
      what: "Maior recuo percentual do topo ao fundo durante o backtest e razão entre ganhos brutos e perdas brutas.",
      does: "Quantifica o estresse máximo que a conta teria enfrentado na janela histórica selecionada.",
      impact: "Se o drawdown for elevado para seu perfil, teste reduzir o Teto Operacional da IA em relação ao capital inicial."
    },
    "bt-kpi-winrate": {
      title: "Backtest: Win Rate & Assimetria",
      what: "Percentual de vendas simuladas encerradas no lucro versus total de operações fechadas.",
      does: "Exibe a contagem exata de trades vencedores e perdedores gerados pelos sinais técnicos.",
      impact: "Avalie sempre em conjunto com o Profit Factor para verificar se os ganhos superam amplamente os stops."
    },
    "bt-kpi-trades": {
      title: "Backtest: Total de Trades & Custos B3",
      what: "Quantidade total de ordens simuladas executadas no período e soma das taxas operacionais da B3.",
      does: "Audita a frequência de giro da estratégia e o impacto real de emolumentos no resultado líquido.",
      impact: "Amostras maiores de trades aumentam a relevância estatística dos indicadores simulados."
    },
    "mkt-radar-panel": {
      title: "Radar Quantitativo Multi-Timeframe B3",
      what: "Painel ao vivo dos ativos monitorados na B3 com RSI(14), Histograma MACD, força de tendência ADX e score de notícias.",
      does: "Combina confluência gráfica e filtro de sentimento para ranquear as melhores oportunidades de Swing Trade.",
      impact: "Use a busca para inspecionar um ticker específico e entender o sinal técnico atual antes de qualquer entrada."
    },
    "mkt-headlines-panel": {
      title: "Notícias RSS & Termômetro de Sentimento",
      what: "Feed de manchetes financeiras sanitizadas localmente contra prompt-injection e pontuadas de -1,00 a +1,00.",
      does: "Reforça sinais técnicos positivos ou veta compras em empresas com noticiário corporativo fortemente negativo.",
      impact: "Mudanças bruscas para sentimento negativo reduzem a confiança de compra da IA naquele papel específico."
    },
    "cap-header-panel": {
      title: "Central de Capital, Cofre & Conciliação B3",
      what: "Visão consolidada de onde está cada centavo da carteira ativa entre bolsa, caixa livre, cofre e liquidação D+2.",
      does: "Permite conciliar instantaneamente o saldo e a custódia com a corretora pelo botão '🔄 Sincronizar com Corretora'.",
      impact: "Em Produção, sincronizar lê o saldo real do terminal Clear MT5 e ajusta automaticamente a base da carteira."
    },
    "cap-invested": {
      title: "Custódia em Ativos & Patrimônio Total",
      what: "Valor financeiro atual aplicado em posições abertas na B3, exibindo no subtítulo o Patrimônio Total (Ativos + Caixa Livre + Cofre).",
      does: "Mostra quanto do seu capital já está comprado em mercado neste exato momento.",
      impact: "Se este valor superar um novo Teto da IA menor que você definir abaixo, o sistema exibirá o alerta de excesso e poderá liquidar a diferença automaticamente."
    },
    "cap-free-cash": {
      title: "Caixa Livre na Carteira",
      what: "Dinheiro disponível em conta fora de ativos comprados e fora do Cofre de Reserva.",
      does: "Abastece novas compras automáticas da IA (limitadas ao Teto IA), transferências para o Cofre ou resgates.",
      impact: "Sobe imediatamente quando posições são vendidas ou você faz aportes; reduz quando o robô compra ativos ou você blinda valores no Cofre."
    },
    "cap-ai-ceiling": {
      title: "Teto Alocado à IA & Poder de Compra Livre",
      what: "Exibe o limite máximo autorizado para a IA operar e detalha no subtítulo quanto já está 'Em ativos' e quanto resta 'Livre p/ IA'.",
      does: "Trava a exposição máxima do robô: a IA jamais compra além de min(Caixa Livre, Teto IA − Em Ativos).",
      impact: "Se 'Em ativos' já atingiu o Teto IA (ou se o Teto IA for R$ 0,00), 'Livre p/ IA' fica em R$ 0,00 e nenhuma nova compra é aberta."
    },
    "cap-vault": {
      title: "Cofre de Reserva Blindado",
      what: "Saldo separado internamente na carteira com bloqueio absoluto contra uso pelo motor de ordens.",
      does: "Isola lucros protegidos ou valores preparados pela Liquidação Inteligente para resgate.",
      impact: "Enquanto estiver no Cofre, esse dinheiro nunca é usado em compras automáticas, mas continua compondo seu Patrimônio Total."
    },
    "cap-settled-d2": {
      title: "Liquidado p/ Saque PIX vs. Pendente D+2",
      what: "Mostra quanto do seu saldo em dinheiro já cumpriu o ciclo financeiro da B3 e pode ser sacado via PIX sem multa.",
      does: "Separa vendas recentes que ainda estão em compensação oficial de 2 dias úteis (Pendente D+2).",
      impact: "Vender ações hoje aumenta o Caixa Livre na hora para novas compras na B3, mas o saque bancário/PIX só libera após a data útil D+2."
    },
    "card-ai-ceiling-form": {
      title: "Configurar Teto Operacional da IA (Step-Up)",
      what: "Controle que define o capital máximo (em R$) que o robô pode manter alocado em posições nesta carteira.",
      does: "Ajusta tanto o limite global de compras quanto o dimensionamento proporcional de cada ordem (inclusive lote fracionário F em contas pequenas).",
      impact: "Reduzir o teto com a caixa marcada vende automaticamente posições desprotegidas excedentes e devolve o valor ao Caixa Livre; definir 0,00 pausa 100% das compras."
    },
    "card-vault-form": {
      title: "Operar Cofre de Reserva (Blindar / Liberar)",
      what: "Ferramenta para mover saldo entre o Caixa Livre operacional e o Cofre Blindado da carteira.",
      does: "'Blindar no Cofre' protege caixa imediatamente; 'Liberar do Cofre' exige confirmação Step-Up para devolver saldo ao giro.",
      impact: "Blindar reduz o Caixa Livre e o Teto Operacional proporcionalmente; liberar restaura o caixa disponível para novas operações ou saque."
    },
    "card-smart-withdraw-form": {
      title: "Liquidação Inteligente p/ Resgate (Step-Up)",
      what: "Automação que prepara dinheiro para saque respeitando seus ativos marcados com 🔒 Proteger e o prazo D+2 da B3.",
      does: "No modo 'Imediata', usa Caixa Livre e vende apenas o necessário da custódia desprotegida; em 'Agendar no Lucro', aguarda atingir a meta patrimonial.",
      impact: "Isola o montante solicitado dentro do Cofre de Reserva, reduz a exposição da IA e informa no cronograma D+2 quando o PIX estará liberado."
    },
    "card-sim-controls": {
      title: "Controles de Capital Simulado (Exclusivo Homologação)",
      what: "Bancada de testes financeiros disponível unicamente no servidor de Homologação Simulada (:9001).",
      does: "Permite redefinir o capital total da carteira do zero ou simular depósitos e retiradas sem afetar a Produção.",
      impact: "Ideal para testar o comportamento do robô com micro-capitais (ex.: R$ 20,00 ou R$ 200,00) exatamente como na conta real."
    },
    "card-sim-reset": {
      title: "Resetar Carteira Simulada (Step-Up)",
      what: "Reinicialização completa desta carteira de Homologação para qualquer valor a partir de R$ 10,00.",
      does: "Zera posições abertas, ordens, snapshots e pendências D+2 desta carteira simulada e define o novo capital inicial.",
      impact: "Apaga o histórico anterior desta carteira simulada e iguala imediatamente Caixa Livre e Teto IA ao novo valor informado."
    },
    "card-sim-deposit": {
      title: "Aportar Caixa Simulado (Step-Up)",
      what: "Simulação de entrada de dinheiro novo (PIX/TED) na carteira de Homologação.",
      does: "Soma o valor ao Caixa Livre e aumenta na mesma medida o Teto Operacional da IA.",
      impact: "Amplia na hora o poder de compra disponível para o próximo ciclo da IA mantendo intactas as posições atuais."
    },
    "card-sim-withdraw": {
      title: "Retirar Caixa Simulado (Step-Up)",
      what: "Simulação de transferência de saída de recursos já liquidados (D+2) da carteira de Homologação.",
      does: "Desconta o valor do saldo liquidado (priorizando valores já separados no Cofre ou no Caixa Livre).",
      impact: "Reduz o patrimônio da carteira simulada; bloqueia caso o valor solicitado ainda esteja pendente em liquidação D+2 ou investido em ações."
    },
    "card-d2-schedule": {
      title: "Cronograma de Liquidação Financeira B3 (D+2)",
      what: "Tabela das vendas líquidas aguardando compensação oficial de 2 dias úteis na câmara da B3.",
      does: "Calcula automaticamente fins de semana e feriados nacionais/B3 para exibir a data exata de crédito.",
      impact: "Na data indicada, o valor migra automaticamente de 'Pendente D+2' para 'Liquidado p/ Saque PIX'."
    },
    "card-capital-ledger": {
      title: "Razão Auditável de Capital",
      what: "Histórico cronológico de todas as movimentações financeiras e de limites realizadas nesta carteira.",
      does: "Registra mudanças de Teto IA, vendas de enquadramento, Cofre, aportes/retiradas simuladas e preparações de saque.",
      impact: "Garante rastreabilidade completa de quem, quando e como cada parâmetro financeiro foi alterado."
    },
    "risk-settings-card": {
      title: "Parâmetros de Risco & Proteção Tributária da Carteira",
      what: "Configurações individuais de defesa de capital e eficiência fiscal aplicadas somente à carteira selecionada.",
      does: "Define Stop-Loss fixo, Trailing Stop móvel no lucro, Escudo PF de isenção R$ 20k/mês, bloqueio de Day-Trade (alíquota 20%) e Telegram.",
      impact: "Apertar stops protege mais cedo contra quedas, mas pode encerrar trades em ruídos curtos; desligar travas fiscais permite girar mais, porém pode gerar IR via DARF."
    },
    "risk-telegram-center": {
      title: "Central de Alertas Telegram da Carteira",
      what: "Diagnóstico instantâneo do bot de notificações Telegram do servidor e disparo de teste para o Chat ID configurado.",
      does: "Indica se o TELEGRAM_TOKEN está presente no ambiente e envia uma mensagem real de validação ao clicar em '📨 Testar Alerta'.",
      impact: "Garante que ordens executadas, stops acionados e alertas de pânico cheguem em tempo real no seu celular."
    },
    "risk-firewall-card": {
      title: "Firewall Financeiro Institucional (Hard-Limits)",
      what: "Conjunto de travas rígidas e imutáveis gravadas no código do servidor para proteção estrutural do patrimônio.",
      does: "Inspeciona toda ordem antes do envio à corretora e barra qualquer violação de concentração ou perda diária.",
      impact: "Mesmo que um sinal externo ou ajuste humano tente exceder estes limites, o Firewall veta a ordem automaticamente."
    },
    "fw-item-conc": {
      title: "Hard-Limit: Concentração Máxima por Ativo (25%)",
      what: "Limite máximo do capital operacional que pode ficar alocado em um único papel (ticker).",
      does: "Obriga diversificação mínima da carteira impedindo aposta excessiva em uma só empresa.",
      impact: "Em micro-carteiras abaixo de R$ 1.000, permite compra mínima de 1 unidade fracionária (1F) desde que caiba no Teto IA."
    },
    "fw-item-sector": {
      title: "Hard-Limit: Exposição Máxima por Setor B3 (40%)",
      what: "Teto acumulado para papéis do mesmo setor econômico (ex.: Bancos, Commodities, Energia Elétrica).",
      does: "Evita que choques regulatórios ou setoriais afetem mais de 40% da carteira simultaneamente.",
      impact: "Quando um setor atinge 40%, o motor busca oportunidades apenas em setores descorrelacionados."
    },
    "fw-item-daily": {
      title: "Hard-Limit: Perda Diária Máxima / Circuit Breaker (3,0%)",
      what: "Disjuntor diário automático baseado na oscilação negativa máxima tolerada no pregão corrente.",
      does: "Suspende imediatamente novas compras na carteira caso o dia atinja -3,0% de perda acumulada.",
      impact: "Protege o patrimônio contra dias de pânico extremo, retomando avaliação normal apenas após estabilização."
    },
    "fw-item-traderisk": {
      title: "Hard-Limit: Risco Máximo por Operação (2,0%)",
      what: "Perda patrimonial máxima aceitável em uma única operação caso o Stop-Loss seja atingido.",
      does: "Calcula a quantidade exata de ações pela distância até o Stop-Loss (ex.: stop de 10% limita a posição a 20% do teto).",
      impact: "Quanto mais largo for o seu Stop-Loss configurado ao lado, menor será o lote comprado para manter o risco contido em 2%."
    },
    "fw-item-exempt": {
      title: "Referência Legal: Teto de Isenção PF Swing Trade (R$ 20.000)",
      what: "Limite mensal de alienação bruta de ações em operações comuns (Swing Trade) isentas de IR para Pessoa Física.",
      does: "Alimenta o Escudo Tributário da carteira (que trava vendas lucrativas preventivamente em R$ 19.500/mês).",
      impact: "Preserva o lucro líquido livre de 15% de IR, sem jamais impedir vendas emergenciais de Stop-Loss."
    },
    "wallets-isolated-panel": {
      title: "Minhas Carteiras Isoladas",
      what: "Gerenciador multi-carteira onde cada conta possui saldo, custódia, risco e chaves AES-256-GCM independentes.",
      does: "Permite alternar a carteira ativa, pausar/ligar automação, sincronizar corretora, editar credenciais ou remover carteiras de teste (em Homologação).",
      impact: "Mudanças feitas em uma carteira nunca interferem nas demais carteiras da sua conta."
    },
    "wallet-isolated-card": {
      title: "Card de Carteira Isolada",
      what: "Resumo individual de conectividade, modo operacional, saldos e controles rápidos desta carteira.",
      does: "Controla Modo Ativo vs. Apenas Monitorar, pausa do robô, sincronização com a corretora, credenciais Step-Up e exclusão (em Homologação).",
      impact: "'Pausar Robô' exibe o selo âmbar ROBÔ PAUSADO e cessa envios de ordens imediatamente; '🔑 Credenciais' reconecta o terminal MT5."
    },
    "connectors-catalog-panel": {
      title: "Catálogo de Conectores de Corretoras B3",
      what: "Lista de integrações suportadas pelo ambiente atual (Clear MT5 real em Produção ou Paper B3 em Homologação).",
      does: "Permite criar novas carteiras isoladas conectadas à corretora ou em modo de monitoramento seguro.",
      impact: "Conectores marcados como WIP criam carteiras estritamente em modo OBSERVE_ONLY sem envio de ordens."
    },
    "connector-catalog-card": {
      title: "Conector de Corretora B3",
      what: "Módulo adaptador responsável pela comunicação de saldo, custódia e execução de ordens na B3.",
      does: "Criptografa credenciais individualmente por usuário e carteira usando AES-256-GCM + derivação HKDF.",
      impact: "Clicar no botão cria uma nova carteira vinculada a este conector sem afetar a carteira atual."
    },
    "bi-kpi-sharpe": {
      title: "Índice de Sharpe Anualizado (252 Pregões)",
      what: "Relação retorno excedente versus volatilidade total (desvio-padrão diário anualizado) da carteira.",
      does: "Avalia se o retorno obtido compensa o nível de oscilação assumido pelo portfólio.",
      impact: "Acima de 1,0 indica boa eficiência risco-retorno; acima de 2,0 reflete alta consistência institucional."
    },
    "bi-kpi-sortino": {
      title: "Índice de Sortino & Calmar Ratio",
      what: "Medida de retorno ajustado que penaliza apenas a volatilidade negativa (quedas), acompanhada do Calmar (retorno / Max Drawdown).",
      does: "Diferencia oscilações benignas de alta das quedas reais que impactam o investidor.",
      impact: "Valores crescentes mostram que os ganhos estão ocorrendo com recuos negativos cada vez mais controlados."
    },
    "bi-kpi-drawdown": {
      title: "Max Drawdown & Drawdown Atual",
      what: "Maior queda percentual registrada do topo histórico até o fundo subsequente na curva de patrimônio.",
      does: "Mede a pior retração já enfrentada pela carteira e a distância atual até o último recorde patrimonial.",
      impact: "Ajustar Teto IA, Cofre e Stop-Loss ajuda a manter o Max Drawdown dentro do seu perfil de tolerância."
    },
    "bi-kpi-profit-factor": {
      title: "Profit Factor (Fator de Lucro)",
      what: "Razão entre a soma bruta de todos os trades vencedores dividida pela soma absoluta de todos os trades perdedores.",
      does: "Resume quantos reais a carteira ganhou para cada R$ 1,00 perdido em stops.",
      impact: "Acima de 1,00 a operação é lucrativa no acumulado; acima de 1,50 indica forte vantagem estatística."
    },
    "bi-kpi-payoff": {
      title: "Payoff Ratio (Assimetria Ganho / Perda Média)",
      what: "Divisão entre o lucro médio das vendas positivas e o prejuízo médio das vendas negativas.",
      does: "Mostra se o Trailing Stop está deixando os lucros correrem mais do que os cortes de Stop-Loss.",
      impact: "Um Payoff alto (ex.: > 1,5) permite gerar lucro consistente mesmo se o Win Rate ficar abaixo de 50%."
    },
    "bi-kpi-expectancy": {
      title: "Expectativa Matemática por Operação",
      what: "Valor financeiro médio esperado (em R$) a cada trade fechado, ponderando Win Rate e Payoff.",
      does: "Indica a geração média líquida de riqueza por execução realizada na carteira.",
      impact: "Expectativa positiva confirma que repetir o processo operacional tende a expandir o patrimônio no longo prazo."
    },
    "bi-connector-banner": {
      title: "Exportação Oficial Power BI (.pbids)",
      what: "Conector pré-configurado para abrir o modelo Star-Schema do Córtex IA diretamente no Microsoft Power BI Desktop.",
      does: "Valida a resposta HTTP 200 e baixa o arquivo .pbids apontando para este servidor com as tabelas fato e dimensão prontas.",
      impact: "Permite montar dashboards corporativos externos sem expor sua senha de login nem permitir envio de ordens."
    },
    "bi-create-token-card": {
      title: "Emitir Token Somente-Leitura Power BI (Step-Up)",
      what: "Gerador de credenciais analíticas dedicadas prefixadas com ctx_bi_ e armazenadas apenas em hash HMAC-SHA256.",
      does: "Autoriza leitura exclusiva das rotas GET /api/bi/v1/ com escopo por carteira, expiração e filtro de IP CIDR opcional.",
      impact: "Qualquer tentativa de usar um token ctx_bi_ para movimentar capital, criar ordens ou ler dados de outro usuário é bloqueada com HTTP 403."
    },
    "bi-params-card": {
      title: "Parâmetros Star-Schema & App Córtex Charts",
      what: "Referência técnica dos endpoints relacionais consumidos pelo Power Query (M) e pelo aplicativo Android Córtex Charts.",
      does: "Documenta a URL base atual, cabeçalho Bearer e nomes exatos das dimensões e tabelas fato.",
      impact: "Facilita auditoria de BI e conexão rápida tanto em Produção (:8000) quanto em Homologação (:9001)."
    },
    "bi-tokens-table-card": {
      title: "Gestão & Revogação de Tokens BI e Mobile",
      what: "Lista de todas as chaves analíticas (ctx_bi_) e mobile (ctx_mob_) emitidas na sua conta com data de último acesso e validade.",
      does: "Permite revogar instantaneamente qualquer integração Power BI ou dispositivo mobile com confirmação.",
      impact: "Revogar um token corta imediatamente o acesso externo correspondente sem encerrar sua sessão Web atual."
    },
    "sec-2fa-card": {
      title: "Autenticação em Duas Etapas (2FA TOTP Offline)",
      what: "Segundo fator criptográfico compatível com Google Authenticator, Authy, 1Password e Bitwarden gerado 100% localmente.",
      does: "Exige código rotativo de 6 dígitos (ou código de recuperação de uso único) no login e nas confirmações Step-Up.",
      impact: "Ativar o 2FA blinda alterações de Teto IA, Cofre, resgates, vendas manuais, credenciais MT5 e pânico mesmo se sua senha for descoberta."
    },
    "sec-password-card": {
      title: "Alteração de Senha Forte (PBKDF2 600k + Pepper)",
      what: "Atualização da credencial principal derivada com 600.000 iterações SHA-256 e segredo de servidor.",
      does: "Substitui sua senha imediatamente e invalida sessões antigas e tokens mobile abertos em outros dispositivos.",
      impact: "Após salvar, qualquer outro computador ou celular conectado precisará autenticar novamente com a nova senha."
    },
    "sec-sessions-card": {
      title: "Sessões Ativas da Conta",
      what: "Painel de dispositivos conectados atualmente à sua conta com IP, horário de criação e expiração.",
      does: "Permite encerrar remotamente todas as outras sessões abertas mantendo apenas a janela atual.",
      impact: "Útil após acessar o Cockpit em redes compartilhadas ou ao notar qualquer IP desconhecido."
    },
    "admin-users-card": {
      title: "Gestão Administrativa de Operadores (Exclusivo Luke)",
      what: "Controle central de contas convidadas, senhas temporárias de 24h, desbloqueio pós-boot e manutenção global.",
      does: "Permite cadastrar operadores com carteiras isoladas, resetar 2FA/senha ou travar o servidor em manutenção.",
      impact: "Ações executadas aqui exigem Step-Up de Luke e são gravadas permanentemente no livro-razão HMAC-SHA256."
    },
    "admin-audit-card": {
      title: "Livro-Razão Imutável HMAC-SHA256 & Exportação",
      what: "Cadeia criptográfica sequencial onde cada evento de segurança assina o hash do evento anterior.",
      does: "Permite validar matematicamente a integridade da cadeia, inspecionar detalhes e exportar o arquivo JSONL para auditoria externa.",
      impact: "Clicar em 'Verificar Cadeia' audita todos os registros desde a criação do banco e confirma ausência de adulteração."
    },
    "admin-logs-card": {
      title: "Terminal de Logs Ao Vivo (Scrubbed)",
      what: "Stream WebSocket autenticado com os eventos operacionais do servidor filtrados contra vazamento de segredos.",
      does: "Exibe ciclos do motor, conexões com a MT5 Bridge e alertas em tempo real com reconexão automática enquanto a aba estiver visível.",
      impact: "'Limpar' apaga apenas a visualização da tela atual sem remover nenhum registro oficial de logs.db."
    }
  };

  let tipEl = null;
  let titleEl = null;
  let whatEl = null;
  let doesEl = null;
  let impactEl = null;
  let activeCard = null;

  function isInteractiveControl(node) {
    if (!node || !node.closest) {
      return false;
    }
    if (node.closest(".card-help-badge")) {
      return false;
    }
    return Boolean(
      node.closest(
        "input, select, textarea, button, a, label.checkbox-row, label.benchmark-toggle, .data-table tbody, canvas"
      )
    );
  }

  function decorateTipCards(rootNode) {
    const scope = rootNode && rootNode.querySelectorAll ? rootNode : document;
    const cards = scope.querySelectorAll("[data-card-tip]");
    cards.forEach(function (card) {
      if (card.getAttribute("data-tip-decorated") === "1") {
        return;
      }
      const key = card.getAttribute("data-card-tip");
      if (!key || !CARD_TIPS[key]) {
        return;
      }
      card.setAttribute("data-tip-decorated", "1");

      if (card.classList.contains("kpi-card")) {
        const lbl = card.querySelector(".kpi-label");
        if (lbl && !lbl.querySelector(".card-help-badge")) {
          const badge = document.createElement("span");
          badge.className = "card-help-badge";
          badge.setAttribute("aria-hidden", "true");
          badge.textContent = "i";
          lbl.appendChild(badge);
        }
        return;
      }

      if (card.classList.contains("preflight-item")) {
        const firstSpan = card.querySelector("span");
        if (firstSpan && !firstSpan.querySelector(".card-help-badge")) {
          const badge = document.createElement("span");
          badge.className = "card-help-badge card-help-inline";
          badge.setAttribute("aria-hidden", "true");
          badge.textContent = "i";
          firstSpan.appendChild(badge);
        }
        return;
      }

      const heading = card.querySelector(".panel-title, strong");
      if (heading && !heading.querySelector(".card-help-badge")) {
        const badge = document.createElement("span");
        badge.className = "card-help-badge card-help-inline";
        badge.setAttribute("aria-hidden", "true");
        badge.textContent = "i";
        heading.appendChild(badge);
      }
    });
  }

  function positionTooltip(card, clientX, clientY) {
    if (!tipEl || !card) {
      return;
    }
    const rect = card.getBoundingClientRect();
    const tipRect = tipEl.getBoundingClientRect();
    const vw = window.innerWidth || document.documentElement.clientWidth;
    const vh = window.innerHeight || document.documentElement.clientHeight;
    const margin = 12;

    let left = rect.left;
    if (rect.width > 460 && typeof clientX === "number" && clientX > 0) {
      left = clientX - tipRect.width * 0.35;
    }
    if (left + tipRect.width > vw - margin) {
      left = vw - tipRect.width - margin;
    }
    if (left < margin) {
      left = margin;
    }

    const isCompactCard =
      card.classList.contains("kpi-card") ||
      card.classList.contains("preflight-item") ||
      card.classList.contains("telegram-alert-bar") ||
      rect.height <= 260;

    let top;
    if (isCompactCard) {
      if (vh - rect.bottom >= tipRect.height + 14) {
        top = rect.bottom + 10;
      } else if (rect.top >= tipRect.height + 14) {
        top = rect.top - tipRect.height - 10;
      } else {
        top = Math.max(margin, Math.min(vh - tipRect.height - margin, (clientY || rect.top) + 16));
      }
    } else {
      if (rect.top >= tipRect.height + 14) {
        top = rect.top - tipRect.height - 10;
      } else if (vh - rect.bottom >= tipRect.height + 14) {
        top = rect.bottom + 10;
      } else {
        const refY = typeof clientY === "number" && clientY > 0 ? clientY : rect.top + 32;
        if (vh - refY >= tipRect.height + 24) {
          top = refY + 18;
        } else {
          top = Math.max(margin, refY - tipRect.height - 18);
        }
      }
    }

    tipEl.style.left = Math.round(left) + "px";
    tipEl.style.top = Math.round(top) + "px";
  }

  function showTooltipForCard(card, clientX, clientY) {
    if (!tipEl || !card) {
      return;
    }
    const openModal = document.querySelector(".modal-backdrop:not([hidden])");
    if (openModal) {
      hideTooltip();
      return;
    }
    const key = card.getAttribute("data-card-tip");
    const info = key ? CARD_TIPS[key] : null;
    if (!info) {
      hideTooltip();
      return;
    }

    if (activeCard !== card) {
      if (activeCard) {
        activeCard.classList.remove("is-tip-active");
      }
      activeCard = card;
      activeCard.classList.add("is-tip-active");
      titleEl.textContent = info.title;
      whatEl.textContent = info.what;
      doesEl.textContent = info.does;
      impactEl.textContent = info.impact;
      tipEl.hidden = false;
    }

    positionTooltip(card, clientX, clientY);
  }

  function hideTooltip() {
    if (activeCard) {
      activeCard.classList.remove("is-tip-active");
      activeCard = null;
    }
    if (tipEl) {
      tipEl.hidden = true;
    }
  }

  function initCardTooltips() {
    tipEl = document.getElementById("cortex-card-tooltip");
    titleEl = document.getElementById("card-tip-title");
    whatEl = document.getElementById("card-tip-what");
    doesEl = document.getElementById("card-tip-does");
    impactEl = document.getElementById("card-tip-impact");

    if (!tipEl || !titleEl || !whatEl || !doesEl || !impactEl) {
      return;
    }

    decorateTipCards(document);

    document.addEventListener("mousemove", function (ev) {
      const target = ev.target;
      if (!target || !target.closest) {
        hideTooltip();
        return;
      }
      const card = target.closest("[data-card-tip]");
      if (!card) {
        hideTooltip();
        return;
      }
      const isKpi = card.classList.contains("kpi-card") || card.classList.contains("preflight-item");
      if (!isKpi && isInteractiveControl(target)) {
        hideTooltip();
        return;
      }
      showTooltipForCard(card, ev.clientX, ev.clientY);
    });

    document.addEventListener("click", function (ev) {
      const badge = ev.target && ev.target.closest ? ev.target.closest(".card-help-badge") : null;
      if (badge) {
        const card = badge.closest("[data-card-tip]");
        if (card) {
          ev.preventDefault();
          ev.stopPropagation();
          if (activeCard === card) {
            hideTooltip();
          } else {
            showTooltipForCard(card, ev.clientX, ev.clientY);
          }
          return;
        }
      }
      if (isInteractiveControl(ev.target)) {
        hideTooltip();
      }
    });

    document.addEventListener("focusin", function (ev) {
      if (isInteractiveControl(ev.target)) {
        hideTooltip();
      }
    });

    window.addEventListener("scroll", hideTooltip, { passive: true });
    window.addEventListener("resize", hideTooltip, { passive: true });
    document.addEventListener("keydown", function (ev) {
      if (ev.key === "Escape") {
        hideTooltip();
      }
    });
  }

  window.CortexCardTooltipsUI = {
    init: initCardTooltips,
    refreshBadges: decorateTipCards,
    hide: hideTooltip,
  };
})();
