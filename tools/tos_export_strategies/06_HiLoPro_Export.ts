# OptionsR — TOS Export Strategy: Hi/Lo Pro
# Payload: HLP|<ts>|<o>|<h>|<l>|<c>|<full_k>|<full_d>|<long_signal>|<short_signal>

input stoch_length = 14;
input k_smooth = 3;
input d_smooth = 3;
input oversold = 20;
input overbought = 80;

def hh = Highest(high, stoch_length);
def ll = Lowest(low, stoch_length);
def fastK = if hh == ll then 50 else 100 * (close - ll) / (hh - ll);
def fullK = SimpleMovingAvg(fastK, k_smooth);
def fullD = SimpleMovingAvg(fullK, d_smooth);

def long_signal = if fullK[1] <= oversold and fullK > oversold then 1 else 0;
def short_signal = if fullK[1] >= overbought and fullK < overbought then 1 else 0;

def yyyy = GetYear(); def mm = GetMonth(); def dd = GetDayOfMonth(GetYYYYMMDD());
def hr = GetHour(); def mn = GetMinute();
def ts = yyyy * 100000000 + mm * 1000000 + dd * 10000 + hr * 100 + mn;

AddOrder(OrderType.BUY_TO_OPEN, yes, open, 1, Color.LIGHT_BLUE, Color.LIGHT_BLUE,
    name = "HLP|" + ts + "|" + open + "|" + high + "|" + low + "|" + close +
           "|" + fullK + "|" + fullD + "|" + long_signal + "|" + short_signal);
AddOrder(OrderType.SELL_TO_CLOSE, yes, close, 1, Color.GRAY, Color.GRAY, name = "HLP_close");
