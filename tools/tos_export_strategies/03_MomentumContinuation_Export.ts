# OptionsR — TOS Export Strategy: Momentum Continuation
# Payload: MC|<ts>|<o>|<h>|<l>|<c>|<ema_fast>|<ema_slow>|<macd>|<signal>|<hist>|<long_dot>|<short_dot>

input fast_length = 12;
input slow_length = 26;
input signal_length = 9;

def emaF = ExpAverage(close, fast_length);
def emaS = ExpAverage(close, slow_length);
def macd = emaF - emaS;
def sig = ExpAverage(macd, signal_length);
def hist = macd - sig;

def long_dot = if emaF > emaS and hist > 0 and hist > hist[1] then 1 else 0;
def short_dot = if emaF < emaS and hist < 0 and hist < hist[1] then 1 else 0;

def yyyy = GetYear(); def mm = GetMonth(); def dd = GetDayOfMonth(GetYYYYMMDD());
def hh = GetHour(); def mn = GetMinute();
def ts = yyyy * 100000000 + mm * 1000000 + dd * 10000 + hh * 100 + mn;

AddOrder(OrderType.BUY_TO_OPEN, yes, open, 1, Color.LIGHT_GREEN, Color.LIGHT_GREEN,
    name = "MC|" + ts + "|" + open + "|" + high + "|" + low + "|" + close +
           "|" + emaF + "|" + emaS + "|" + macd + "|" + sig + "|" + hist +
           "|" + long_dot + "|" + short_dot);
AddOrder(OrderType.SELL_TO_CLOSE, yes, close, 1, Color.GRAY, Color.GRAY, name = "MC_close");
