#property copyright "Projeto Cortex IA"
#property version   "3.20"

string g_rpc_folder = "cortex_rpc";
ulong  g_last_hb_ms = 0;
ulong  g_last_housekeeping_ms = 0;
string g_processed_req_ids[128];
string g_processed_req_resps[128];
int    g_processed_req_idx = 0;
string g_processed_cids[128];
string g_processed_cid_resps[128];
int    g_processed_cid_idx = 0;
string g_proc_watch_names[64];
ulong  g_proc_watch_ms[64];
int    g_proc_watch_count = 0;

string JsonEscape(const string raw)
{
   string out = "";
   int len = StringLen(raw);
   for(int i = 0; i < len; i++)
   {
      ushort ch = StringGetCharacter(raw, i);
      if(ch == '"')       out += "\\\"";
      else if(ch == '\\') out += "\\\\";
      else if(ch == 8)    out += "\\b";
      else if(ch == 12)   out += "\\f";
      else if(ch == '\n') out += "\\n";
      else if(ch == '\r') out += "\\r";
      else if(ch == '\t') out += "\\t";
      else if(ch < 32 || ch == 127)
         out += StringFormat("\\u%04X", (uint)ch);
      else if(ch >= 0xD800 && ch <= 0xDFFF)
         out += "\\uFFFD";
      else
         out += ShortToString(ch);
   }
   return out;
}

string JsonDouble(const double val, const int digits = 8)
{
   if(!MathIsValidNumber(val))
      return "0.0";
   return DoubleToString(val, digits);
}

long GetServerTzOffsetSec()
{
   if(!TerminalInfoInteger(TERMINAL_CONNECTED))
      return 0;
   return (long)(TimeTradeServer() - TimeGMT());
}

bool IsBrokerAuthenticated()
{
   return (TerminalInfoInteger(TERMINAL_CONNECTED) != 0 && AccountInfoInteger(ACCOUNT_LOGIN) != 0);
}

bool WriteAtomicJson(const string final_rel_path, const string tmp_rel_path, const string payload)
{
   int h = INVALID_HANDLE;
   for(int attempt = 0; attempt < 3; attempt++)
   {
      h = FileOpen(tmp_rel_path, FILE_WRITE | FILE_TXT | FILE_ANSI | FILE_COMMON, '\n', CP_UTF8);
      if(h != INVALID_HANDLE)
         break;
      Sleep(5);
   }
   if(h == INVALID_HANDLE)
      return false;

   FileWriteString(h, payload);
   FileFlush(h);
   FileClose(h);

   for(int attempt = 0; attempt < 3; attempt++)
   {
      if(FileMove(tmp_rel_path, FILE_COMMON, final_rel_path, FILE_COMMON | FILE_REWRITE))
         return true;
      Sleep(5);
   }
   FileDelete(tmp_rel_path, FILE_COMMON);
   return false;
}

string BuildAccountPayload()
{
   bool term_connected = (TerminalInfoInteger(TERMINAL_CONNECTED) != 0);
   long login          = AccountInfoInteger(ACCOUNT_LOGIN);
   bool connected      = (term_connected && login > 0);
   bool term_trade     = (TerminalInfoInteger(TERMINAL_TRADE_ALLOWED) != 0);
   bool mql_trade      = (MQLInfoInteger(MQL_TRADE_ALLOWED) != 0);
   bool acc_trade      = (AccountInfoInteger(ACCOUNT_TRADE_ALLOWED) != 0);
   bool acc_expert     = (AccountInfoInteger(ACCOUNT_TRADE_EXPERT) != 0);
   bool trade_allowed  = (term_trade && mql_trade && acc_trade && acc_expert);
   long tz_offset      = GetServerTzOffsetSec();

   string server   = AccountInfoString(ACCOUNT_SERVER);
   string currency = AccountInfoString(ACCOUNT_CURRENCY);
   double balance  = AccountInfoDouble(ACCOUNT_BALANCE);
   double credit   = AccountInfoDouble(ACCOUNT_CREDIT);
   double assets   = AccountInfoDouble(ACCOUNT_ASSETS);
   double equity   = AccountInfoDouble(ACCOUNT_EQUITY);
   double margin   = AccountInfoDouble(ACCOUNT_MARGIN);
   double free_m   = AccountInfoDouble(ACCOUNT_MARGIN_FREE);

   string j = "{";
   j += "\"ok\":true,";
   j += "\"connected\":" + (connected ? "true" : "false") + ",";
   j += "\"terminal_connected\":" + (term_connected ? "true" : "false") + ",";
   j += "\"trade_allowed\":" + (trade_allowed ? "true" : "false") + ",";
   j += "\"terminal_trade_allowed\":" + (term_trade ? "true" : "false") + ",";
   j += "\"expert_trade_allowed\":" + (mql_trade ? "true" : "false") + ",";
   j += "\"account_trade_allowed\":" + (acc_trade ? "true" : "false") + ",";
   j += "\"account_expert_allowed\":" + (acc_expert ? "true" : "false") + ",";
   j += "\"login\":" + IntegerToString(login) + ",";
   j += "\"server\":\"" + JsonEscape(server) + "\",";
   j += "\"currency\":\"" + JsonEscape(currency) + "\",";
   j += "\"balance\":" + JsonDouble(balance, 2) + ",";
   j += "\"credit\":" + JsonDouble(credit, 2) + ",";
   j += "\"assets\":" + JsonDouble(assets, 2) + ",";
   j += "\"equity\":" + JsonDouble(equity, 2) + ",";
   j += "\"margin\":" + JsonDouble(margin, 2) + ",";
   j += "\"margin_free\":" + JsonDouble(free_m, 2) + ",";
   j += "\"free_margin\":" + JsonDouble(free_m, 2) + ",";
   j += "\"server_time\":" + IntegerToString((long)TimeCurrent()) + ",";
   j += "\"tz_offset_sec\":" + IntegerToString(tz_offset);
   j += "}";
   return j;
}

void WriteHeartbeat()
{
   string payload = BuildAccountPayload();
   if(!WriteAtomicJson(g_rpc_folder + "\\heartbeat.json", g_rpc_folder + "\\heartbeat.tmp", payload))
      Print("[CortexBridgeEA] AVISO: falha ao gravar heartbeat.json (err=", GetLastError(), ")");
   g_last_hb_ms = GetTickCount64();
}

string GetParam(const string &keys[], const string &vals[], const int count, const string key, const string def_val = "")
{
   for(int i = 0; i < count; i++)
   {
      if(keys[i] == key)
         return vals[i];
   }
   return def_val;
}

ENUM_TIMEFRAMES ResolveTimeframe(string tf)
{
   StringTrimLeft(tf);
   StringTrimRight(tf);
   StringToUpper(tf);
   if(tf == "1"     || tf == "M1"  || tf == "1M")  return PERIOD_M1;
   if(tf == "5"     || tf == "M5"  || tf == "5M")  return PERIOD_M5;
   if(tf == "15"    || tf == "M15" || tf == "15M") return PERIOD_M15;
   if(tf == "30"    || tf == "M30" || tf == "30M") return PERIOD_M30;
   if(tf == "60"    || tf == "16385" || tf == "H1"  || tf == "1H" || tf == "60M") return PERIOD_H1;
   if(tf == "240"   || tf == "16388" || tf == "H4"  || tf == "4H")  return PERIOD_H4;
   if(tf == "16408" || tf == "D1"  || tf == "1D")  return PERIOD_D1;
   if(tf == "32769" || tf == "W1"  || tf == "1W")  return PERIOD_W1;
   if(tf == "49153" || tf == "MN1" || tf == "MN")  return PERIOD_MN1;
   return PERIOD_D1;
}

bool EnsureSymbolSelected(const string sym)
{
   if(StringLen(sym) == 0)
      return false;
   if(SymbolSelect(sym, true))
      return true;
   Sleep(50);
   return SymbolSelect(sym, true);
}

double NormalizeToTickSize(const string sym, const double val)
{
   if(val <= 0.0 || !MathIsValidNumber(val))
      return 0.0;
   int digits = (int)SymbolInfoInteger(sym, SYMBOL_DIGITS);
   if(digits < 0)
      digits = 2;
   double tick_size = SymbolInfoDouble(sym, SYMBOL_TRADE_TICK_SIZE);
   if(tick_size > 0.0)
      return NormalizeDouble(MathRound(val / tick_size) * tick_size, digits);
   return NormalizeDouble(val, digits);
}

ENUM_ORDER_TYPE_FILLING ResolveFillingMode(const string sym)
{
   long fmode = SymbolInfoInteger(sym, SYMBOL_FILLING_MODE);
   if((fmode & SYMBOL_FILLING_IOC) != 0)
      return ORDER_FILLING_IOC;
   if((fmode & SYMBOL_FILLING_FOK) != 0)
      return ORDER_FILLING_FOK;
   return ORDER_FILLING_RETURN;
}

string GetBaseB3Symbol(const string sym)
{
   int len = StringLen(sym);
   if(len >= 6 && StringGetCharacter(sym, len - 1) == 'F')
   {
      ushort prev_ch = StringGetCharacter(sym, len - 2);
      if(prev_ch >= '0' && prev_ch <= '9')
         return StringSubstr(sym, 0, len - 1);
   }
   return sym;
}

bool QueryDealsByOrderEx(
   ulong order_ticket,
   double &filled_vol,
   double &avg_price,
   double &total_fee,
   ulong &last_deal_ticket,
   int &deal_count
)
{
   filled_vol       = 0.0;
   avg_price        = 0.0;
   total_fee        = 0.0;
   last_deal_ticket = 0;
   deal_count       = 0;
   if(order_ticket == 0)
      return false;

   datetime ref_time = TimeCurrent();
   if(ref_time <= 0)
      ref_time = TimeTradeServer();
   datetime from_dt = (ref_time > 86400 ? ref_time - 86400 : (datetime)0);
   datetime to_dt   = ref_time + 120;
   if(!HistorySelect(from_dt, to_dt))
      return false;

   double weighted_notional = 0.0;
   int total = HistoryDealsTotal();
   for(int i = 0; i < total; i++)
   {
      ulong deal_ticket = HistoryDealGetTicket(i);
      if(deal_ticket == 0)
         continue;
      if(HistoryDealGetInteger(deal_ticket, DEAL_ORDER) != (long)order_ticket)
         continue;
      long entry = HistoryDealGetInteger(deal_ticket, DEAL_ENTRY);
      if(entry != DEAL_ENTRY_IN && entry != DEAL_ENTRY_OUT && entry != DEAL_ENTRY_INOUT)
         continue;
      double dvol = HistoryDealGetDouble(deal_ticket, DEAL_VOLUME);
      if(dvol <= 0.0)
         continue;
      double dpx  = HistoryDealGetDouble(deal_ticket, DEAL_PRICE);
      double comm = HistoryDealGetDouble(deal_ticket, DEAL_COMMISSION);
      double dfee = HistoryDealGetDouble(deal_ticket, DEAL_FEE);
      filled_vol += dvol;
      weighted_notional += (dvol * dpx);
      total_fee += MathAbs(comm + dfee);
      last_deal_ticket = deal_ticket;
      deal_count++;
   }
   if(filled_vol > 0.0)
      avg_price = weighted_notional / filled_vol;
   return (deal_count > 0 && filled_vol > 0.0);
}

bool QueryDealsByOrder(ulong order_ticket, double &filled_vol, double &avg_price, double &total_fee)
{
   ulong last_deal = 0;
   int   dcount    = 0;
   return QueryDealsByOrderEx(order_ticket, filled_vol, avg_price, total_fee, last_deal, dcount);
}

void AppendSelectedPositionJson(string &j, bool &first, const string filter_symbol, const long tz_offset)
{
   ulong ticket = (ulong)PositionGetInteger(POSITION_TICKET);
   if(ticket == 0)
      return;
   string sym = PositionGetString(POSITION_SYMBOL);
   if(StringLen(filter_symbol) > 0 && sym != filter_symbol)
      return;

   long   ptype   = PositionGetInteger(POSITION_TYPE);
   long   magic   = PositionGetInteger(POSITION_MAGIC);
   long   ptime   = PositionGetInteger(POSITION_TIME);
   double vol     = PositionGetDouble(POSITION_VOLUME);
   double popen   = PositionGetDouble(POSITION_PRICE_OPEN);
   double pcurr   = PositionGetDouble(POSITION_PRICE_CURRENT);
   double sl      = PositionGetDouble(POSITION_SL);
   double tp      = PositionGetDouble(POSITION_TP);
   double profit  = PositionGetDouble(POSITION_PROFIT);
   string comment = PositionGetString(POSITION_COMMENT);

   if(!first) j += ",";
   first = false;
   j += "{";
   j += "\"ticket\":" + IntegerToString((long)ticket) + ",";
   j += "\"symbol\":\"" + JsonEscape(sym) + "\",";
   j += "\"type\":" + IntegerToString(ptype) + ",";
   j += "\"magic\":" + IntegerToString(magic) + ",";
   j += "\"time\":" + IntegerToString(ptime) + ",";
   j += "\"tz_offset_sec\":" + IntegerToString(tz_offset) + ",";
   j += "\"volume\":" + JsonDouble(vol, 4) + ",";
   j += "\"price_open\":" + JsonDouble(popen, 4) + ",";
   j += "\"price_current\":" + JsonDouble(pcurr, 4) + ",";
   j += "\"sl\":" + JsonDouble(sl, 4) + ",";
   j += "\"tp\":" + JsonDouble(tp, 4) + ",";
   j += "\"profit\":" + JsonDouble(profit, 2) + ",";
   j += "\"comment\":\"" + JsonEscape(comment) + "\"";
   j += "}";
}

string HandlePositions(const long filter_ticket, const string filter_symbol)
{
   long tz_offset = GetServerTzOffsetSec();
   string j = "{\"ok\":true,\"tz_offset_sec\":" + IntegerToString(tz_offset) + ",\"positions\":[";
   bool first = true;

   if(filter_ticket > 0)
   {
      if(PositionSelectByTicket((ulong)filter_ticket))
         AppendSelectedPositionJson(j, first, filter_symbol, tz_offset);
   }
   else
   {
      int total = PositionsTotal();
      for(int i = total - 1; i >= 0; i--)
      {
         ulong ticket = PositionGetTicket(i);
         if(ticket == 0)
            continue;
         AppendSelectedPositionJson(j, first, filter_symbol, tz_offset);
      }
   }

   j += "]}";
   return j;
}

string HandleOrders(const string filter_symbol)
{
   long tz_offset = GetServerTzOffsetSec();
   string j = "{\"ok\":true,\"tz_offset_sec\":" + IntegerToString(tz_offset) + ",\"orders\":[";
   bool first = true;
   int total = OrdersTotal();
   for(int i = total - 1; i >= 0; i--)
   {
      ulong ticket = OrderGetTicket(i);
      if(ticket == 0)
         continue;
      string sym = OrderGetString(ORDER_SYMBOL);
      if(StringLen(filter_symbol) > 0 && sym != filter_symbol)
         continue;

      long   otype   = OrderGetInteger(ORDER_TYPE);
      long   magic   = OrderGetInteger(ORDER_MAGIC);
      long   tsetup  = OrderGetInteger(ORDER_TIME_SETUP);
      double vol     = OrderGetDouble(ORDER_VOLUME_CURRENT);
      double popen   = OrderGetDouble(ORDER_PRICE_OPEN);
      double sl      = OrderGetDouble(ORDER_SL);
      double tp      = OrderGetDouble(ORDER_TP);
      string comment = OrderGetString(ORDER_COMMENT);

      if(!first) j += ",";
      first = false;
      j += "{";
      j += "\"ticket\":" + IntegerToString((long)ticket) + ",";
      j += "\"symbol\":\"" + JsonEscape(sym) + "\",";
      j += "\"type\":" + IntegerToString(otype) + ",";
      j += "\"magic\":" + IntegerToString(magic) + ",";
      j += "\"time_setup\":" + IntegerToString(tsetup) + ",";
      j += "\"tz_offset_sec\":" + IntegerToString(tz_offset) + ",";
      j += "\"volume\":" + JsonDouble(vol, 4) + ",";
      j += "\"price_open\":" + JsonDouble(popen, 4) + ",";
      j += "\"sl\":" + JsonDouble(sl, 4) + ",";
      j += "\"tp\":" + JsonDouble(tp, 4) + ",";
      j += "\"comment\":\"" + JsonEscape(comment) + "\"";
      j += "}";
   }
   j += "]}";
   return j;
}

string HandleSymbolInfo(const string sym)
{
   if(!IsBrokerAuthenticated())
      return "{\"ok\":false,\"error_code\":-10004,\"error\":\"waiting_broker_auth\"}";

   if(!EnsureSymbolSelected(sym))
      return "{\"ok\":false,\"error_code\":4301,\"error\":\"Symbol not found\"}";

   int digits = (int)SymbolInfoInteger(sym, SYMBOL_DIGITS);
   double point = SymbolInfoDouble(sym, SYMBOL_POINT);
   if(point <= 0.0)
   {
      for(int k = 0; k < 8 && point <= 0.0; k++)
      {
         Sleep(50);
         digits = (int)SymbolInfoInteger(sym, SYMBOL_DIGITS);
         point  = SymbolInfoDouble(sym, SYMBOL_POINT);
      }
   }
   if(point <= 0.0)
      return "{\"ok\":false,\"error_code\":4301,\"error\":\"Symbol metadata unavailable\"}";

   double tick_size     = SymbolInfoDouble(sym, SYMBOL_TRADE_TICK_SIZE);
   double bid           = SymbolInfoDouble(sym, SYMBOL_BID);
   double ask           = SymbolInfoDouble(sym, SYMBOL_ASK);
   double last_px       = SymbolInfoDouble(sym, SYMBOL_LAST);
   double vmin          = SymbolInfoDouble(sym, SYMBOL_VOLUME_MIN);
   double vmax          = SymbolInfoDouble(sym, SYMBOL_VOLUME_MAX);
   double vstep         = SymbolInfoDouble(sym, SYMBOL_VOLUME_STEP);
   long   fmode         = SymbolInfoInteger(sym, SYMBOL_FILLING_MODE);
   long   tmode         = SymbolInfoInteger(sym, SYMBOL_TRADE_MODE);
   int    trade_exemode = (int)SymbolInfoInteger(sym, SYMBOL_TRADE_EXEMODE);
   int    stops_level   = (int)SymbolInfoInteger(sym, SYMBOL_TRADE_STOPS_LEVEL);
   string desc          = SymbolInfoString(sym, SYMBOL_DESCRIPTION);
   string curr_p        = SymbolInfoString(sym, SYMBOL_CURRENCY_PROFIT);

   int out_digits = (digits > 0 ? digits : 2);
   string j = "{\"ok\":true,\"data\":{";
   j += "\"name\":\"" + JsonEscape(sym) + "\",";
   j += "\"description\":\"" + JsonEscape(desc) + "\",";
   j += "\"currency_profit\":\"" + JsonEscape(curr_p) + "\",";
   j += "\"digits\":" + IntegerToString(digits) + ",";
   j += "\"point\":" + JsonDouble(point, 8) + ",";
   j += "\"tick_size\":" + JsonDouble(tick_size, 8) + ",";
   j += "\"bid\":" + JsonDouble(bid, out_digits) + ",";
   j += "\"ask\":" + JsonDouble(ask, out_digits) + ",";
   j += "\"last\":" + JsonDouble(last_px, out_digits) + ",";
   j += "\"volume_min\":" + JsonDouble(vmin, 4) + ",";
   j += "\"volume_max\":" + JsonDouble(vmax, 4) + ",";
   j += "\"volume_step\":" + JsonDouble(vstep, 4) + ",";
   j += "\"filling_mode\":" + IntegerToString(fmode) + ",";
   j += "\"trade_mode\":" + IntegerToString(tmode) + ",";
   j += "\"trade_exemode\":" + IntegerToString(trade_exemode) + ",";
   j += "\"stops_level\":" + IntegerToString(stops_level);
   j += "}}";
   return j;
}

string HandleTick(const string sym)
{
   if(!IsBrokerAuthenticated())
      return "{\"ok\":false,\"error_code\":-10004,\"error\":\"waiting_broker_auth\"}";

   if(!EnsureSymbolSelected(sym))
      return "{\"ok\":false,\"error_code\":4301,\"error\":\"Symbol not found\"}";

   MqlTick tick;
   ZeroMemory(tick);
   bool got = SymbolInfoTick(sym, tick);
   for(int k = 0; k < 8 && (!got || (tick.bid <= 0.0 && tick.ask <= 0.0 && tick.last <= 0.0)); k++)
   {
      Sleep(50);
      got = SymbolInfoTick(sym, tick);
   }
   if(!got || (tick.bid <= 0.0 && tick.ask <= 0.0 && tick.last <= 0.0 && tick.time <= 0))
      return "{\"ok\":false,\"error_code\":4303,\"error\":\"Tick not found\"}";

   int digits = (int)SymbolInfoInteger(sym, SYMBOL_DIGITS);
   int out_digits = (digits > 0 ? digits : 2);
   long tz_offset = GetServerTzOffsetSec();

   string j = "{\"ok\":true,\"tz_offset_sec\":" + IntegerToString(tz_offset) + ",\"data\":{";
   j += "\"time\":" + IntegerToString((long)tick.time) + ",";
   j += "\"bid\":" + JsonDouble(tick.bid, out_digits) + ",";
   j += "\"ask\":" + JsonDouble(tick.ask, out_digits) + ",";
   j += "\"last\":" + JsonDouble(tick.last, out_digits) + ",";
   j += "\"volume\":" + IntegerToString((long)tick.volume) + ",";
   j += "\"time_msc\":" + IntegerToString((long)tick.time_msc) + ",";
   j += "\"flags\":" + IntegerToString((long)tick.flags) + ",";
   j += "\"volume_real\":" + JsonDouble(tick.volume_real, 4) + ",";
   j += "\"tz_offset_sec\":" + IntegerToString(tz_offset);
   j += "}}";
   return j;
}

string HandleTicksBatch(const string raw_symbols)
{
   if(!IsBrokerAuthenticated())
      return "{\"ok\":false,\"error_code\":-10004,\"error\":\"waiting_broker_auth\"}";

   long tz_offset = GetServerTzOffsetSec();
   string parts[];
   int raw_cnt = StringSplit(raw_symbols, ',', parts);
   if(raw_cnt <= 0)
      return "{\"ok\":true,\"tz_offset_sec\":" + IntegerToString(tz_offset) + ",\"ticks\":{}}";

   string valid_syms[];
   int valid_cnt = 0;
   for(int i = 0; i < raw_cnt && valid_cnt < 500; i++)
   {
      string s = parts[i];
      StringTrimLeft(s);
      StringTrimRight(s);
      StringToUpper(s);
      if(StringLen(s) == 0)
         continue;
      bool dup = false;
      for(int d = 0; d < valid_cnt; d++)
      {
         if(valid_syms[d] == s)
         {
            dup = true;
            break;
         }
      }
      if(dup)
         continue;
      if(SymbolSelect(s, true))
      {
         ArrayResize(valid_syms, valid_cnt + 1);
         valid_syms[valid_cnt] = s;
         valid_cnt++;
      }
   }

   MqlTick ticks_arr[];
   bool got_arr[];
   ArrayResize(ticks_arr, valid_cnt);
   ArrayResize(got_arr, valid_cnt);
   bool any_missing = false;

   for(int i = 0; i < valid_cnt; i++)
   {
      ZeroMemory(ticks_arr[i]);
      bool got = SymbolInfoTick(valid_syms[i], ticks_arr[i]);
      bool has_data = (got && (ticks_arr[i].bid > 0.0 || ticks_arr[i].ask > 0.0 || ticks_arr[i].last > 0.0 || ticks_arr[i].time > 0));
      got_arr[i] = has_data;
      if(!has_data)
         any_missing = true;
   }

   if(any_missing)
   {
      Sleep(40);
      for(int i = 0; i < valid_cnt; i++)
      {
         if(got_arr[i])
            continue;
         ZeroMemory(ticks_arr[i]);
         bool got = SymbolInfoTick(valid_syms[i], ticks_arr[i]);
         got_arr[i] = (got && (ticks_arr[i].bid > 0.0 || ticks_arr[i].ask > 0.0 || ticks_arr[i].last > 0.0 || ticks_arr[i].time > 0));
      }
   }

   string j = "{\"ok\":true,\"tz_offset_sec\":" + IntegerToString(tz_offset) + ",\"ticks\":{";
   bool first = true;
   for(int i = 0; i < valid_cnt; i++)
   {
      if(!got_arr[i])
         continue;
      string sym = valid_syms[i];
      int digits = (int)SymbolInfoInteger(sym, SYMBOL_DIGITS);
      int out_digits = (digits > 0 ? digits : 2);
      if(!first)
         j += ",";
      first = false;
      j += "\"" + JsonEscape(sym) + "\":{";
      j += "\"bid\":" + JsonDouble(ticks_arr[i].bid, out_digits) + ",";
      j += "\"ask\":" + JsonDouble(ticks_arr[i].ask, out_digits) + ",";
      j += "\"last\":" + JsonDouble(ticks_arr[i].last, out_digits) + ",";
      j += "\"volume\":" + IntegerToString((long)ticks_arr[i].volume) + ",";
      j += "\"volume_real\":" + JsonDouble(ticks_arr[i].volume_real, 4) + ",";
      j += "\"time\":" + IntegerToString((long)ticks_arr[i].time) + ",";
      j += "\"time_msc\":" + IntegerToString((long)ticks_arr[i].time_msc) + ",";
      j += "\"flags\":" + IntegerToString((long)ticks_arr[i].flags);
      j += "}";
   }
   j += "}}";
   return j;
}

string HandleRates(const string sym, const string tf_str, int start_pos, int count)
{
   if(!IsBrokerAuthenticated())
      return "{\"ok\":false,\"error_code\":-10004,\"error\":\"waiting_broker_auth\"}";

   if(!EnsureSymbolSelected(sym))
      return "{\"ok\":false,\"error_code\":4301,\"error\":\"Symbol not found\"}";

   if(start_pos < 0) start_pos = 0;
   if(count < 1) count = 1;
   if(count > 1000) count = 1000;
   ENUM_TIMEFRAMES tf = ResolveTimeframe(tf_str);

   MqlRates rates[];
   ArraySetAsSeries(rates, false);
   int copied = CopyRates(sym, tf, start_pos, count, rates);
   for(int k = 0; k < 8 && copied <= 0; k++)
   {
      Sleep(50);
      copied = CopyRates(sym, tf, start_pos, count, rates);
   }
   if(copied <= 0)
      return "{\"ok\":false,\"error_code\":4401,\"error\":\"Rates not found\"}";

   int digits = (int)SymbolInfoInteger(sym, SYMBOL_DIGITS);
   int out_digits = (digits > 0 ? digits : 2);
   long tz_offset = GetServerTzOffsetSec();

   string j = "{\"ok\":true,\"tz_offset_sec\":" + IntegerToString(tz_offset) + ",\"rates\":[";
   for(int i = 0; i < copied; i++)
   {
      if(i > 0) j += ",";
      j += "{";
      j += "\"time\":" + IntegerToString((long)rates[i].time) + ",";
      j += "\"open\":" + JsonDouble(rates[i].open, out_digits) + ",";
      j += "\"high\":" + JsonDouble(rates[i].high, out_digits) + ",";
      j += "\"low\":" + JsonDouble(rates[i].low, out_digits) + ",";
      j += "\"close\":" + JsonDouble(rates[i].close, out_digits) + ",";
      j += "\"tick_volume\":" + IntegerToString((long)rates[i].tick_volume) + ",";
      j += "\"spread\":" + IntegerToString((long)rates[i].spread) + ",";
      j += "\"real_volume\":" + IntegerToString((long)rates[i].real_volume);
      j += "}";
   }
   j += "]}";
   return j;
}

void PopulateTradeRequest(MqlTradeRequest &req, const string &keys[], const string &vals[], const int n)
{
   ZeroMemory(req);
   string sym = GetParam(keys, vals, n, "symbol", "");
   if(StringLen(sym) > 0)
      EnsureSymbolSelected(sym);

   req.action       = (ENUM_TRADE_REQUEST_ACTIONS)StringToInteger(GetParam(keys, vals, n, "action", "1"));
   req.magic        = (ulong)StringToInteger(GetParam(keys, vals, n, "magic", "234000"));
   ulong order_ticket = (ulong)StringToInteger(GetParam(keys, vals, n, "order", "0"));
   if(order_ticket > 0)
      req.order     = order_ticket;
   req.symbol       = sym;
   req.volume       = StringToDouble(GetParam(keys, vals, n, "volume", "0"));
   req.price        = StringToDouble(GetParam(keys, vals, n, "price", "0"));
   req.stoplimit    = StringToDouble(GetParam(keys, vals, n, "stoplimit", "0"));
   req.sl           = StringToDouble(GetParam(keys, vals, n, "sl", "0"));
   req.tp           = StringToDouble(GetParam(keys, vals, n, "tp", "0"));
   req.deviation    = (ulong)StringToInteger(GetParam(keys, vals, n, "deviation", "20"));
   req.type         = (ENUM_ORDER_TYPE)StringToInteger(GetParam(keys, vals, n, "type", "0"));
   req.type_filling = (ENUM_ORDER_TYPE_FILLING)StringToInteger(GetParam(keys, vals, n, "type_filling", "1"));
   req.type_time    = (ENUM_ORDER_TYPE_TIME)StringToInteger(GetParam(keys, vals, n, "type_time", "0"));
   req.expiration   = (datetime)StringToInteger(GetParam(keys, vals, n, "expiration", "0"));
   req.comment      = GetParam(keys, vals, n, "comment", "CortexIA");
   req.position     = (ulong)StringToInteger(GetParam(keys, vals, n, "position", "0"));
   req.position_by  = (ulong)StringToInteger(GetParam(keys, vals, n, "position_by", "0"));

   if(StringLen(sym) > 0)
   {
      if(req.price > 0.0)
         req.price = NormalizeToTickSize(sym, req.price);
      if(req.stoplimit > 0.0)
         req.stoplimit = NormalizeToTickSize(sym, req.stoplimit);
      if(req.sl > 0.0)
         req.sl = NormalizeToTickSize(sym, req.sl);
      if(req.tp > 0.0)
         req.tp = NormalizeToTickSize(sym, req.tp);
   }

   if(req.action == TRADE_ACTION_DEAL)
   {
      req.type_time  = ORDER_TIME_GTC;
      req.expiration = 0;
      req.sl         = 0.0;
      req.tp         = 0.0;
      if(StringLen(sym) > 0)
         req.type_filling = ResolveFillingMode(sym);
   }
}

string HandleOrderCheck(const string &keys[], const string &vals[], const int n)
{
   MqlTradeRequest req;
   MqlTradeCheckResult res;
   ZeroMemory(res);
   PopulateTradeRequest(req, keys, vals, n);

   ResetLastError();
   bool ok = OrderCheck(req, res);
   int err = GetLastError();
   if(!ok && res.retcode == 0)
      return "{\"ok\":false,\"error_code\":" + IntegerToString(err) + ",\"error\":\"OrderCheck failed\"}";

   string j = "{\"ok\":true,\"data\":{";
   j += "\"retcode\":" + IntegerToString((long)res.retcode) + ",";
   j += "\"balance\":" + JsonDouble(res.balance, 2) + ",";
   j += "\"equity\":" + JsonDouble(res.equity, 2) + ",";
   j += "\"profit\":" + JsonDouble(res.profit, 2) + ",";
   j += "\"margin\":" + JsonDouble(res.margin, 2) + ",";
   j += "\"margin_free\":" + JsonDouble(res.margin_free, 2) + ",";
   j += "\"margin_level\":" + JsonDouble(res.margin_level, 2) + ",";
   j += "\"comment\":\"" + JsonEscape(res.comment) + "\"";
   j += "}}";
   return j;
}

void ApplyPostFillSLTPForSymbol(const string target_sym, const double req_sl, const double req_tp, const bool wait_for_pos)
{
   if(StringLen(target_sym) == 0 || (req_sl <= 0.0 && req_tp <= 0.0))
      return;
   EnsureSymbolSelected(target_sym);
   bool has_pos = PositionSelect(target_sym);
   if(!has_pos && wait_for_pos)
   {
      for(int attempt = 0; attempt < 4 && !has_pos; attempt++)
      {
         Sleep(50);
         has_pos = PositionSelect(target_sym);
      }
   }
   if(!has_pos)
      return;

   int total = PositionsTotal();
   for(int i = total - 1; i >= 0; i--)
   {
      ulong pticket = PositionGetTicket(i);
      if(pticket == 0)
         continue;
      if(PositionGetString(POSITION_SYMBOL) != target_sym)
         continue;
      double cur_sl = PositionGetDouble(POSITION_SL);
      double cur_tp = PositionGetDouble(POSITION_TP);
      MqlTradeRequest sreq;
      MqlTradeResult  sres;
      ZeroMemory(sreq);
      ZeroMemory(sres);
      sreq.action   = TRADE_ACTION_SLTP;
      sreq.position = pticket;
      sreq.symbol   = target_sym;
      sreq.sl       = (req_sl > 0.0 ? NormalizeToTickSize(target_sym, req_sl) : NormalizeToTickSize(target_sym, cur_sl));
      sreq.tp       = (req_tp > 0.0 ? NormalizeToTickSize(target_sym, req_tp) : NormalizeToTickSize(target_sym, cur_tp));
      ResetLastError();
      OrderSend(sreq, sres);
   }
}

bool ExecuteSingleLegOrder(
   const MqlTradeRequest &base_req,
   const string leg_sym,
   const double leg_vol,
   ulong &out_order,
   ulong &out_deal,
   uint &out_retcode,
   uint &out_request_id,
   int &out_retcode_ext,
   double &out_filled_vol,
   double &out_avg_price,
   double &out_fee,
   double &out_bid,
   double &out_ask,
   string &out_comment,
   int &out_err_code
)
{
   out_order       = 0;
   out_deal        = 0;
   out_retcode     = 0;
   out_request_id  = 0;
   out_retcode_ext = 0;
   out_filled_vol  = 0.0;
   out_avg_price   = 0.0;
   out_fee         = 0.0;
   out_bid         = 0.0;
   out_ask         = 0.0;
   out_comment     = "";
   out_err_code    = 0;

   if(StringLen(leg_sym) > 0 && !EnsureSymbolSelected(leg_sym))
   {
      out_err_code = 4301;
      out_comment  = "Symbol not found";
      return false;
   }

   MqlTradeRequest req = base_req;
   req.symbol = leg_sym;
   req.volume = leg_vol;

   if(req.action == TRADE_ACTION_DEAL)
   {
      req.type_time    = ORDER_TIME_GTC;
      req.expiration   = 0;
      req.sl           = 0.0;
      req.tp           = 0.0;
      req.type_filling = ResolveFillingMode(leg_sym);

      MqlTick tick;
      ZeroMemory(tick);
      bool got_tick = SymbolInfoTick(leg_sym, tick);
      double target_px = req.price;
      if(target_px <= 0.0 || leg_sym != base_req.symbol)
      {
         if(got_tick)
         {
            if(req.type == ORDER_TYPE_BUY)
               target_px = (tick.ask > 0.0 ? tick.ask : (tick.last > 0.0 ? tick.last : req.price));
            else
               target_px = (tick.bid > 0.0 ? tick.bid : (tick.last > 0.0 ? tick.last : req.price));
         }
      }
      req.price = NormalizeToTickSize(leg_sym, target_px);
   }
   else if(StringLen(leg_sym) > 0)
   {
      if(req.price > 0.0)
         req.price = NormalizeToTickSize(leg_sym, req.price);
      if(req.stoplimit > 0.0)
         req.stoplimit = NormalizeToTickSize(leg_sym, req.stoplimit);
      if(req.sl > 0.0)
         req.sl = NormalizeToTickSize(leg_sym, req.sl);
      if(req.tp > 0.0)
         req.tp = NormalizeToTickSize(leg_sym, req.tp);
   }

   MqlTradeResult res;
   ZeroMemory(res);
   ResetLastError();
   bool ok = OrderSend(req, res);
   int err = GetLastError();

   if(req.action == TRADE_ACTION_DEAL && res.retcode == TRADE_RETCODE_INVALID_FILL)
   {
      ENUM_ORDER_TYPE_FILLING fallbacks[3];
      fallbacks[0] = ORDER_FILLING_IOC;
      fallbacks[1] = ORDER_FILLING_FOK;
      fallbacks[2] = ORDER_FILLING_RETURN;
      ENUM_ORDER_TYPE_FILLING initial_fill = req.type_filling;
      for(int f = 0; f < 3; f++)
      {
         if(fallbacks[f] == initial_fill)
            continue;
         req.type_filling = fallbacks[f];
         ZeroMemory(res);
         ResetLastError();
         ok  = OrderSend(req, res);
         err = GetLastError();
         if(res.retcode != TRADE_RETCODE_INVALID_FILL)
            break;
      }
   }

   if(!ok && res.retcode == 0)
   {
      out_err_code = err;
      out_comment  = "OrderSend failed";
      return false;
   }

   out_retcode     = res.retcode;
   out_order       = res.order;
   out_deal        = res.deal;
   out_request_id  = res.request_id;
   out_retcode_ext = res.retcode_external;
   out_filled_vol  = res.volume;
   out_avg_price   = res.price;
   out_bid         = res.bid;
   out_ask         = res.ask;
   out_comment     = res.comment;

   if(req.action == TRADE_ACTION_DEAL && out_order > 0)
   {
      if(out_retcode == TRADE_RETCODE_PLACED || out_retcode == TRADE_RETCODE_DONE_PARTIAL || out_filled_vol <= 0.0)
      {
         double q0_vol = 0.0, q0_px = 0.0, q0_fee = 0.0;
         ulong  q0_deal = 0;
         int    q0_cnt  = 0;
         if(QueryDealsByOrderEx(out_order, q0_vol, q0_px, q0_fee, q0_deal, q0_cnt))
         {
            out_filled_vol = q0_vol;
            if(q0_px > 0.0) out_avg_price = q0_px;
            out_fee = q0_fee;
            if(q0_deal > 0) out_deal = q0_deal;
         }

         for(int poll = 0; poll < 3; poll++)
         {
            if(out_filled_vol >= leg_vol - 1e-6 && !OrderSelect(out_order))
               break;
            Sleep(150);
            double q_vol = 0.0, q_px = 0.0, q_fee = 0.0;
            ulong  q_deal = 0;
            int    q_cnt  = 0;
            if(QueryDealsByOrderEx(out_order, q_vol, q_px, q_fee, q_deal, q_cnt))
            {
               out_filled_vol = q_vol;
               if(q_px > 0.0) out_avg_price = q_px;
               out_fee = q_fee;
               if(q_deal > 0) out_deal = q_deal;
            }
         }
      }
      else if(out_retcode == TRADE_RETCODE_DONE)
      {
         double q_vol = 0.0, q_px = 0.0, q_fee = 0.0;
         ulong  q_deal = 0;
         int    q_cnt  = 0;
         if(QueryDealsByOrderEx(out_order, q_vol, q_px, q_fee, q_deal, q_cnt))
         {
            out_filled_vol = q_vol;
            if(q_px > 0.0) out_avg_price = q_px;
            out_fee = q_fee;
            if(q_deal > 0) out_deal = q_deal;
         }
      }

      if(OrderSelect(out_order))
      {
         MqlTradeRequest req_cancel;
         MqlTradeResult  res_cancel;
         ZeroMemory(req_cancel);
         ZeroMemory(res_cancel);
         req_cancel.action = TRADE_ACTION_REMOVE;
         req_cancel.order  = out_order;
         req_cancel.symbol = OrderGetString(ORDER_SYMBOL);
         if(StringLen(req_cancel.symbol) == 0)
            req_cancel.symbol = leg_sym;
         ResetLastError();
         OrderSend(req_cancel, res_cancel);
         Sleep(80);

         double f_vol = 0.0, f_px = 0.0, f_fee = 0.0;
         ulong  f_deal = 0;
         int    f_cnt  = 0;
         if(QueryDealsByOrderEx(out_order, f_vol, f_px, f_fee, f_deal, f_cnt))
         {
            out_filled_vol = f_vol;
            if(f_px > 0.0) out_avg_price = f_px;
            out_fee = f_fee;
            if(f_deal > 0) out_deal = f_deal;
         }
      }

      if(out_filled_vol >= leg_vol - 1e-6)
         out_retcode = TRADE_RETCODE_DONE;
      else if(out_filled_vol > 0.0)
         out_retcode = TRADE_RETCODE_DONE_PARTIAL;
   }

   return true;
}

bool FindProcessedCid(const string cid, string &cached_resp)
{
   if(StringLen(cid) == 0)
      return false;
   for(int i = 0; i < 128; i++)
   {
      if(g_processed_cids[i] == cid)
      {
         cached_resp = g_processed_cid_resps[i];
         return true;
      }
   }
   return false;
}

void RecordProcessedCid(const string cid, const string resp)
{
   if(StringLen(cid) == 0)
      return;
   g_processed_cids[g_processed_cid_idx]      = cid;
   g_processed_cid_resps[g_processed_cid_idx] = resp;
   g_processed_cid_idx = (g_processed_cid_idx + 1) % 128;
}

string ExecuteOrderRequest(const string &keys[], const string &vals[], const int n)
{
   string cid = GetParam(keys, vals, n, "cid", "");
   StringTrimLeft(cid);
   StringTrimRight(cid);
   if(StringLen(cid) == 0)
   {
      string raw_comm = GetParam(keys, vals, n, "comment", "");
      StringTrimLeft(raw_comm);
      StringTrimRight(raw_comm);
      if(StringLen(raw_comm) > 0 && raw_comm != "CortexIA")
         cid = raw_comm;
   }
   string cached_cid_resp = "";
   if(StringLen(cid) > 0 && FindProcessedCid(cid, cached_cid_resp) && StringLen(cached_cid_resp) > 0)
      return cached_cid_resp;

   double requested_sl = StringToDouble(GetParam(keys, vals, n, "sl", "0"));
   double requested_tp = StringToDouble(GetParam(keys, vals, n, "tp", "0"));

   MqlTradeRequest req;
   PopulateTradeRequest(req, keys, vals, n);

   ulong order_ticket = (ulong)StringToInteger(GetParam(keys, vals, n, "order", "0"));
   if(order_ticket > 0)
      req.order = order_ticket;

   string leg_symbols[];
   double leg_volumes[];
   int    leg_count = 0;

   if(req.action == TRADE_ACTION_DEAL && StringLen(req.symbol) > 0 && req.volume > 0.0)
   {
      double vstep = SymbolInfoDouble(req.symbol, SYMBOL_VOLUME_STEP);
      int sym_len  = StringLen(req.symbol);
      bool ends_f  = (sym_len >= 6 && StringGetCharacter(req.symbol, sym_len - 1) == 'F');
      int total_qty = (int)MathRound(req.volume);
      if(!ends_f && vstep >= 100.0 && total_qty > 0 && (total_qty % 100) != 0)
      {
         string frac_sym = req.symbol + "F";
         if(EnsureSymbolSelected(frac_sym))
         {
            int std_qty  = (total_qty / 100) * 100;
            int frac_rem = total_qty - std_qty;
            if(std_qty > 0)
            {
               ArrayResize(leg_symbols, leg_count + 1);
               ArrayResize(leg_volumes, leg_count + 1);
               leg_symbols[leg_count] = req.symbol;
               leg_volumes[leg_count] = (double)std_qty;
               leg_count++;
            }
            while(frac_rem > 0)
            {
               int chunk = (frac_rem > 99 ? 99 : frac_rem);
               ArrayResize(leg_symbols, leg_count + 1);
               ArrayResize(leg_volumes, leg_count + 1);
               leg_symbols[leg_count] = frac_sym;
               leg_volumes[leg_count] = (double)chunk;
               leg_count++;
               frac_rem -= chunk;
            }
         }
      }
   }

   if(leg_count == 0)
   {
      ArrayResize(leg_symbols, 1);
      ArrayResize(leg_volumes, 1);
      leg_symbols[0] = req.symbol;
      leg_volumes[0] = req.volume;
      leg_count = 1;
   }

   ulong  agg_order       = 0;
   ulong  agg_deal        = 0;
   uint   agg_retcode     = 0;
   uint   agg_request_id  = 0;
   int    agg_retcode_ext = 0;
   double agg_filled_vol  = 0.0;
   double agg_notional    = 0.0;
   double agg_fee         = 0.0;
   double agg_bid         = 0.0;
   double agg_ask         = 0.0;
   string agg_comment     = "";
   int    last_err        = 0;
   bool   any_leg_sent    = false;

   string filled_leg_syms[];
   int    filled_leg_cnt = 0;

   for(int i = 0; i < leg_count; i++)
   {
      ulong  l_order   = 0;
      ulong  l_deal    = 0;
      uint   l_retcode = 0;
      uint   l_req_id  = 0;
      int    l_ret_ext = 0;
      double l_fvol    = 0.0;
      double l_apx     = 0.0;
      double l_fee     = 0.0;
      double l_bid     = 0.0;
      double l_ask     = 0.0;
      string l_comm    = "";
      int    l_err     = 0;

      bool ok_leg = ExecuteSingleLegOrder(
         req,
         leg_symbols[i],
         leg_volumes[i],
         l_order,
         l_deal,
         l_retcode,
         l_req_id,
         l_ret_ext,
         l_fvol,
         l_apx,
         l_fee,
         l_bid,
         l_ask,
         l_comm,
         l_err
      );
      if(!ok_leg)
      {
         last_err    = l_err;
         agg_comment = l_comm;
         continue;
      }
      any_leg_sent = true;
      if(agg_order == 0 && l_order > 0)
         agg_order = l_order;
      if(l_deal > 0)
         agg_deal = l_deal;
      agg_retcode     = l_retcode;
      agg_request_id  = l_req_id;
      agg_retcode_ext = l_ret_ext;
      agg_bid         = l_bid;
      agg_ask         = l_ask;
      if(StringLen(l_comm) > 0)
         agg_comment = l_comm;
      if(l_fvol > 0.0)
      {
         agg_filled_vol += l_fvol;
         agg_notional   += (l_fvol * l_apx);
         agg_fee        += l_fee;
         ArrayResize(filled_leg_syms, filled_leg_cnt + 1);
         filled_leg_syms[filled_leg_cnt] = leg_symbols[i];
         filled_leg_cnt++;
      }
   }

   if(!any_leg_sent)
      return "{\"ok\":false,\"error_code\":" + IntegerToString(last_err) + ",\"error\":\"" + JsonEscape(agg_comment) + "\"}";

   double final_price = (agg_filled_vol > 0.0 ? (agg_notional / agg_filled_vol) : 0.0);
   if(req.action == TRADE_ACTION_DEAL)
   {
      if(agg_filled_vol >= req.volume - 1e-6 && req.volume > 0.0)
         agg_retcode = TRADE_RETCODE_DONE;
      else if(agg_filled_vol > 0.0)
         agg_retcode = TRADE_RETCODE_DONE_PARTIAL;

      if(agg_filled_vol > 0.0 && (requested_sl > 0.0 || requested_tp > 0.0))
      {
         for(int s = 0; s < filled_leg_cnt; s++)
            ApplyPostFillSLTPForSymbol(filled_leg_syms[s], requested_sl, requested_tp, true);

         string base_sym = GetBaseB3Symbol(req.symbol);
         int blen = StringLen(base_sym);
         bool has_frac_twin = false;
         if(blen >= 5)
         {
            ushort tail_ch = StringGetCharacter(base_sym, blen - 1);
            if(tail_ch >= '0' && tail_ch <= '9')
               has_frac_twin = true;
         }
         if(StringLen(base_sym) > 0)
            ApplyPostFillSLTPForSymbol(base_sym, requested_sl, requested_tp, false);
         if(has_frac_twin)
            ApplyPostFillSLTPForSymbol(base_sym + "F", requested_sl, requested_tp, false);
      }
   }

   if(agg_filled_vol > 0.0 || agg_retcode == 10008 || agg_retcode == 10009 || agg_retcode == 10010)
      WriteHeartbeat();

   int digits = (StringLen(req.symbol) > 0 ? (int)SymbolInfoInteger(req.symbol, SYMBOL_DIGITS) : 2);
   int out_digits = (digits > 0 ? digits : 2);

   string j = "{\"ok\":true,\"data\":{";
   j += "\"retcode\":" + IntegerToString((long)agg_retcode) + ",";
   j += "\"deal\":" + IntegerToString((long)agg_deal) + ",";
   j += "\"order\":" + IntegerToString((long)agg_order) + ",";
   j += "\"volume\":" + JsonDouble(agg_filled_vol, 4) + ",";
   j += "\"price\":" + JsonDouble(final_price, out_digits) + ",";
   j += "\"fee\":" + JsonDouble(agg_fee, 4) + ",";
   j += "\"bid\":" + JsonDouble(agg_bid, out_digits) + ",";
   j += "\"ask\":" + JsonDouble(agg_ask, out_digits) + ",";
   j += "\"comment\":\"" + JsonEscape(agg_comment) + "\",";
   j += "\"request_id\":" + IntegerToString((long)agg_request_id) + ",";
   j += "\"retcode_external\":" + IntegerToString((long)agg_retcode_ext);
   j += "}}";
   if(StringLen(cid) > 0)
      RecordProcessedCid(cid, j);
   return j;
}

string HandleOrderSend(const string &keys[], const string &vals[], const int n)
{
   return ExecuteOrderRequest(keys, vals, n);
}

string HandleDealSummaryByOrder(const string &keys[], const string &vals[], const int n)
{
   string raw_ot = GetParam(keys, vals, n, "order_ticket", GetParam(keys, vals, n, "order", GetParam(keys, vals, n, "ticket", "0")));
   ulong ord_ticket = (ulong)StringToInteger(raw_ot);
   if(ord_ticket == 0)
      return "{\"ok\":false,\"error_code\":4001,\"error\":\"Invalid order_ticket\"}";

   double filled_vol = 0.0;
   double avg_price  = 0.0;
   double total_fee  = 0.0;
   ulong  last_deal  = 0;
   int    deal_cnt   = 0;
   QueryDealsByOrderEx(ord_ticket, filled_vol, avg_price, total_fee, last_deal, deal_cnt);
   bool is_open = OrderSelect(ord_ticket);

   string body = "";
   body += "\"order_ticket\":" + IntegerToString((long)ord_ticket) + ",";
   body += "\"filled_volume\":" + JsonDouble(filled_vol, 4) + ",";
   body += "\"volume\":" + JsonDouble(filled_vol, 4) + ",";
   body += "\"avg_price\":" + JsonDouble(avg_price, 4) + ",";
   body += "\"price\":" + JsonDouble(avg_price, 4) + ",";
   body += "\"total_fee\":" + JsonDouble(total_fee, 4) + ",";
   body += "\"fee\":" + JsonDouble(total_fee, 4) + ",";
   body += "\"deal\":" + IntegerToString((long)last_deal) + ",";
   body += "\"deal_count\":" + IntegerToString(deal_cnt) + ",";
   body += "\"order_open\":" + (is_open ? "true" : "false");

   string j = "{\"ok\":true," + body + ",\"data\":{" + body + "}}";
   return j;
}

string HandleCancelOrder(const string &keys[], const string &vals[], const int n)
{
   string raw_ot = GetParam(keys, vals, n, "order_ticket", GetParam(keys, vals, n, "order", GetParam(keys, vals, n, "ticket", "0")));
   ulong ord_ticket = (ulong)StringToInteger(raw_ot);
   if(ord_ticket == 0)
      return "{\"ok\":false,\"error_code\":4001,\"error\":\"Invalid order_ticket\"}";

   if(!OrderSelect(ord_ticket))
   {
      string body_closed = "";
      body_closed += "\"order_ticket\":" + IntegerToString((long)ord_ticket) + ",";
      body_closed += "\"cancelled\":false,";
      body_closed += "\"already_closed\":true,";
      body_closed += "\"retcode\":10009,";
      body_closed += "\"comment\":\"Order not open\"";
      return "{\"ok\":true," + body_closed + ",\"data\":{" + body_closed + "}}";
   }

   string ord_sym = OrderGetString(ORDER_SYMBOL);
   MqlTradeRequest req;
   MqlTradeResult  res;
   ZeroMemory(req);
   ZeroMemory(res);
   req.action = TRADE_ACTION_REMOVE;
   req.order  = ord_ticket;
   req.symbol = ord_sym;

   ResetLastError();
   bool ok = OrderSend(req, res);
   int err = GetLastError();
   if(!ok && res.retcode == 0 && OrderSelect(ord_ticket))
      return "{\"ok\":false,\"error_code\":" + IntegerToString(err) + ",\"error\":\"Cancel OrderSend failed\"}";

   bool cancelled = (res.retcode == TRADE_RETCODE_PLACED || res.retcode == TRADE_RETCODE_DONE || !OrderSelect(ord_ticket));
   string body = "";
   body += "\"order_ticket\":" + IntegerToString((long)ord_ticket) + ",";
   body += "\"cancelled\":" + (cancelled ? "true" : "false") + ",";
   body += "\"already_closed\":false,";
   body += "\"retcode\":" + IntegerToString((long)res.retcode) + ",";
   body += "\"comment\":\"" + JsonEscape(res.comment) + "\"";
   return "{\"ok\":true," + body + ",\"data\":{" + body + "}}";
}

string HandleModifySLTP(const string &keys[], const string &vals[], const int n)
{
   string raw_ticket = GetParam(keys, vals, n, "ticket", GetParam(keys, vals, n, "position", "0"));
   ulong pos_ticket  = (ulong)StringToInteger(raw_ticket);
   string sym        = GetParam(keys, vals, n, "symbol", "");
   double new_sl     = StringToDouble(GetParam(keys, vals, n, "sl", "0"));
   double new_tp     = StringToDouble(GetParam(keys, vals, n, "tp", "0"));

   bool selected = false;
   if(pos_ticket > 0)
      selected = PositionSelectByTicket(pos_ticket);
   if(!selected && StringLen(sym) > 0)
      selected = PositionSelect(sym);

   if(!selected)
      return "{\"ok\":false,\"error_code\":4753,\"error\":\"Position not found\"}";

   ulong actual_ticket = (ulong)PositionGetInteger(POSITION_TICKET);
   string actual_sym   = PositionGetString(POSITION_SYMBOL);
   double cur_tp       = PositionGetDouble(POSITION_TP);
   EnsureSymbolSelected(actual_sym);

   int digits = (int)SymbolInfoInteger(actual_sym, SYMBOL_DIGITS);
   if(digits <= 0) digits = 2;

   MqlTradeRequest req;
   MqlTradeResult res;
   ZeroMemory(req);
   ZeroMemory(res);

   req.action   = TRADE_ACTION_SLTP;
   req.position = actual_ticket;
   req.symbol   = actual_sym;
   req.sl       = (new_sl > 0.0 ? NormalizeToTickSize(actual_sym, new_sl) : 0.0);
   req.tp       = (new_tp > 0.0 ? NormalizeToTickSize(actual_sym, new_tp) : NormalizeToTickSize(actual_sym, cur_tp));

   ResetLastError();
   bool ok = OrderSend(req, res);
   int err = GetLastError();
   if(!ok && res.retcode == 0)
      return "{\"ok\":false,\"error_code\":" + IntegerToString(err) + ",\"error\":\"SLTP OrderSend failed\"}";

   string j = "{\"ok\":true,\"data\":{";
   j += "\"retcode\":" + IntegerToString((long)res.retcode) + ",";
   j += "\"ticket\":" + IntegerToString((long)actual_ticket) + ",";
   j += "\"sl\":" + JsonDouble(req.sl, digits) + ",";
   j += "\"tp\":" + JsonDouble(req.tp, digits) + ",";
   j += "\"comment\":\"" + JsonEscape(res.comment) + "\"";
   j += "}}";
   return j;
}

string HandleCancelAllOrders(const string filter_symbol)
{
   int cancelled = 0;
   int failed = 0;
   int total = OrdersTotal();
   for(int i = total - 1; i >= 0; i--)
   {
      ulong ord_ticket = OrderGetTicket(i);
      if(ord_ticket == 0)
         continue;
      string ord_sym = OrderGetString(ORDER_SYMBOL);
      if(StringLen(filter_symbol) > 0 && ord_sym != filter_symbol)
         continue;

      MqlTradeRequest req;
      MqlTradeResult res;
      ZeroMemory(req);
      ZeroMemory(res);

      req.action = TRADE_ACTION_REMOVE;
      req.order  = ord_ticket;
      req.symbol = ord_sym;

      ResetLastError();
      bool ok = OrderSend(req, res);
      if(ok && (res.retcode == 10008 || res.retcode == 10009))
         cancelled++;
      else
         failed++;
   }

   string j = "{\"ok\":true,";
   j += "\"cancelled_count\":" + IntegerToString(cancelled) + ",";
   j += "\"failed_count\":" + IntegerToString(failed);
   j += "}";
   return j;
}

void SortStringQueue(string &arr[], const int count)
{
   for(int i = 1; i < count; i++)
   {
      string cur = arr[i];
      int j = i - 1;
      while(j >= 0 && StringCompare(arr[j], cur, true) > 0)
      {
         arr[j + 1] = arr[j];
         j--;
      }
      arr[j + 1] = cur;
   }
}

bool FindProcessedReqId(const string req_id, string &cached_resp)
{
   if(StringLen(req_id) == 0)
      return false;
   for(int i = 0; i < 128; i++)
   {
      if(g_processed_req_ids[i] == req_id)
      {
         cached_resp = g_processed_req_resps[i];
         return true;
      }
   }
   return false;
}

void RecordProcessedReqId(const string req_id, const string resp)
{
   if(StringLen(req_id) == 0)
      return;
   g_processed_req_ids[g_processed_req_idx]   = req_id;
   g_processed_req_resps[g_processed_req_idx] = resp;
   g_processed_req_idx = (g_processed_req_idx + 1) % 128;
}

string DispatchAction(const string cmd, const string &keys[], const string &vals[], const int n)
{
   string sym = GetParam(keys, vals, n, "symbol", "");

   if(cmd == "heartbeat" || cmd == "account")
      return BuildAccountPayload();
   if(cmd == "symbol_select")
   {
      bool sel = EnsureSymbolSelected(sym);
      return sel ? "{\"ok\":true}" : "{\"ok\":false,\"error_code\":4301,\"error\":\"Could not select symbol\"}";
   }
   if(cmd == "symbol_info")
      return HandleSymbolInfo(sym);
   if(cmd == "tick")
      return HandleTick(sym);
   if(cmd == "ticks_batch")
   {
      string syms_csv = GetParam(keys, vals, n, "symbols", sym);
      return HandleTicksBatch(syms_csv);
   }
   if(cmd == "rates")
   {
      string tf     = GetParam(keys, vals, n, "timeframe", "D1");
      int start_pos = (int)StringToInteger(GetParam(keys, vals, n, "start_pos", "0"));
      if(start_pos < 0) start_pos = 0;
      int cnt       = (int)StringToInteger(GetParam(keys, vals, n, "count", "120"));
      return HandleRates(sym, tf, start_pos, cnt);
   }
   if(cmd == "positions")
   {
      long flt_ticket = StringToInteger(GetParam(keys, vals, n, "ticket", "0"));
      return HandlePositions(flt_ticket, sym);
   }
   if(cmd == "orders")
      return HandleOrders(sym);
   if(cmd == "order_check")
      return HandleOrderCheck(keys, vals, n);
   if(cmd == "order_send")
      return ExecuteOrderRequest(keys, vals, n);
   if(cmd == "deal_summary_by_order")
      return HandleDealSummaryByOrder(keys, vals, n);
   if(cmd == "cancel_order")
      return HandleCancelOrder(keys, vals, n);
   if(cmd == "sltp")
      return HandleModifySLTP(keys, vals, n);
   if(cmd == "cancel_all")
      return HandleCancelAllOrders(sym);

   return "{\"ok\":false,\"error_code\":4000,\"error\":\"Unknown command\"}";
}

void ProcessRequestFile(const string base_name)
{
   string req_rel  = g_rpc_folder + "\\" + base_name;
   string proc_rel = req_rel + ".proc";

   if(!FileMove(req_rel, FILE_COMMON, proc_rel, FILE_COMMON))
      return;

   int h = INVALID_HANDLE;
   for(int attempt = 0; attempt < 3; attempt++)
   {
      h = FileOpen(proc_rel, FILE_READ | FILE_TXT | FILE_ANSI | FILE_COMMON | FILE_SHARE_READ | FILE_SHARE_WRITE, '\n', CP_UTF8);
      if(h != INVALID_HANDLE)
         break;
      Sleep(5);
   }
   if(h == INVALID_HANDLE)
   {
      FileDelete(proc_rel, FILE_COMMON);
      return;
   }

   string keys[];
   string vals[];
   int n = 0;

   while(!FileIsEnding(h))
   {
      string line = FileReadString(h);
      StringTrimLeft(line);
      StringTrimRight(line);
      if(StringLen(line) == 0)
         continue;
      int eq = StringFind(line, "=");
      if(eq <= 0)
         continue;
      string k = StringSubstr(line, 0, eq);
      string v = StringSubstr(line, eq + 1);
      StringTrimLeft(k);
      StringTrimRight(k);
      StringTrimLeft(v);
      StringTrimRight(v);

      ArrayResize(keys, n + 1);
      ArrayResize(vals, n + 1);
      keys[n] = k;
      vals[n] = v;
      n++;
   }
   FileClose(h);

   string req_id = base_name;
   if(StringFind(req_id, "req_") == 0)
      req_id = StringSubstr(req_id, 4);
   int dot = StringFind(req_id, ".cmd");
   if(dot < 0)
      dot = StringFind(req_id, ".json");
   if(dot > 0)
      req_id = StringSubstr(req_id, 0, dot);
   req_id = GetParam(keys, vals, n, "req_id", req_id);

   string resp = "";
   if(!FindProcessedReqId(req_id, resp))
   {
      string cmd = GetParam(keys, vals, n, "cmd", "");
      if(StringLen(cmd) == 0)
         cmd = GetParam(keys, vals, n, "rpc_action", "");
      StringToLower(cmd);
      resp = DispatchAction(cmd, keys, vals, n);
      RecordProcessedReqId(req_id, resp);
   }
   else if(StringLen(resp) == 0)
   {
      resp = "{\"ok\":false,\"error_code\":10099,\"error\":\"Duplicate req_id suppressed\"}";
   }

   string tmp_rel   = g_rpc_folder + "\\resp_" + req_id + ".tmp";
   string final_rel = g_rpc_folder + "\\resp_" + req_id + ".json";
   if(!WriteAtomicJson(final_rel, tmp_rel, resp))
      Print("[CortexBridgeEA] ERRO ao gravar resposta RPC: ", final_rel, " (err=", GetLastError(), ")");

   FileDelete(proc_rel, FILE_COMMON);
}

string ExtractBaseName(string raw_path)
{
   string bname = raw_path;
   int sl = StringFind(bname, "\\");
   while(sl >= 0)
   {
      bname = StringSubstr(bname, sl + 1);
      sl = StringFind(bname, "\\");
   }
   int fsl = StringFind(bname, "/");
   while(fsl >= 0)
   {
      bname = StringSubstr(bname, fsl + 1);
      fsl = StringFind(bname, "/");
   }
   return bname;
}

void CleanupStaleProcFiles()
{
   ulong now_ms = GetTickCount64();
   string found = "";
   string live_names[];
   int live_count = 0;

   long sh = FileFindFirst(g_rpc_folder + "\\*.proc", found, FILE_COMMON);
   if(sh != INVALID_HANDLE)
   {
      do
      {
         string bname = ExtractBaseName(found);
         if(StringLen(bname) > 5 && live_count < 64)
         {
            ArrayResize(live_names, live_count + 1);
            live_names[live_count] = bname;
            live_count++;
         }
      }
      while(FileFindNext(sh, found) && live_count < 64);
      FileFindClose(sh);
   }

   string next_names[64];
   ulong  next_ms[64];
   int    next_count = 0;

   for(int i = 0; i < live_count; i++)
   {
      string nm = live_names[i];
      ulong seen_at = 0;
      bool was_seen = false;
      for(int w = 0; w < g_proc_watch_count; w++)
      {
         if(g_proc_watch_names[w] == nm)
         {
            seen_at  = g_proc_watch_ms[w];
            was_seen = true;
            break;
         }
      }

      if(was_seen && (now_ms - seen_at) >= 60000)
      {
         FileDelete(g_rpc_folder + "\\" + nm, FILE_COMMON);
      }
      else if(next_count < 64)
      {
         next_names[next_count] = nm;
         next_ms[next_count]    = (was_seen ? seen_at : now_ms);
         next_count++;
      }
   }

   for(int k = 0; k < next_count; k++)
   {
      g_proc_watch_names[k] = next_names[k];
      g_proc_watch_ms[k]    = next_ms[k];
   }
   g_proc_watch_count = next_count;
   g_last_housekeeping_ms = now_ms;
}

void PollRpcQueue()
{
   string found = "";
   string queue[];
   int qcount = 0;

   long sh = FileFindFirst(g_rpc_folder + "\\req_*.cmd", found, FILE_COMMON);
   if(sh != INVALID_HANDLE)
   {
      do
      {
         string bname = ExtractBaseName(found);
         if(StringLen(bname) > 0 && StringFind(bname, "req_") == 0)
         {
            ArrayResize(queue, qcount + 1);
            queue[qcount] = bname;
            qcount++;
         }
      }
      while(FileFindNext(sh, found) && qcount < 64);
      FileFindClose(sh);
   }

   if(qcount > 0)
   {
      ArrayResize(queue, qcount);
      if(qcount > 1)
         SortStringQueue(queue, qcount);
      for(int i = 0; i < qcount; i++)
         ProcessRequestFile(queue[i]);
   }
}

int OnInit()
{
   for(int i = 0; i < 128; i++)
   {
      g_processed_req_ids[i]   = "";
      g_processed_req_resps[i] = "";
      g_processed_cids[i]      = "";
      g_processed_cid_resps[i] = "";
   }
   g_processed_req_idx = 0;
   g_processed_cid_idx = 0;
   g_proc_watch_count  = 0;

   FolderCreate(g_rpc_folder, FILE_COMMON);
   EventSetMillisecondTimer(25);
   WriteHeartbeat();
   g_last_housekeeping_ms = GetTickCount64();
   Print("[CortexBridgeEA] Iniciado em ", Symbol(),
         " | Connected=", TerminalInfoInteger(TERMINAL_CONNECTED),
         " | TerminalTradeAllowed=", TerminalInfoInteger(TERMINAL_TRADE_ALLOWED),
         " | ExpertTradeAllowed=", MQLInfoInteger(MQL_TRADE_ALLOWED));
   return(INIT_SUCCEEDED);
}

void OnDeinit(const int reason)
{
   EventKillTimer();
}

void OnTimer()
{
   PollRpcQueue();
   ulong now_ms = GetTickCount64();
   if(now_ms - g_last_hb_ms >= 1000)
      WriteHeartbeat();
   if(now_ms - g_last_housekeeping_ms >= 5000)
      CleanupStaleProcFiles();
}

void OnTick()
{
   PollRpcQueue();
}
