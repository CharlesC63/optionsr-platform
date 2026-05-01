# OptionsR — TOS Export Strategy: 10x Bars
# Payload: 10x|<ts>|<o>|<h>|<l>|<c>|<v>|<state>|<plus_di>|<minus_di>|<adx>
# state: 1=bull, -1=bear, 0=neutral

input adx_period = 14;
input plus_di_period = 14;
input minus_di_period = 14;
input adx_threshold = 20.0;
input plus_di_threshold = 20.0;
input minus_di_threshold = 20.0;

def hi = high; def lo = low; def cl = close;
def upMove = hi - hi[1];
def downMove = lo[1] - lo;
def plusDM = if upMove > downMove and upMove > 0 then upMove else 0;
def minusDM = if downMove > upMove and downMove > 0 then downMove else 0;
def tr = TrueRange(hi, cl, lo);
def atr = WildersAverage(tr, adx_period);
def plusDI = 100 * WildersAverage(plusDM, plus_di_period) / atr;
def minusDI = 100 * WildersAverage(minusDM, minus_di_period) / atr;
def dx = 100 * AbsValue(plusDI - minusDI) / (plusDI + minusDI);
def adx = WildersAverage(dx, adx_period);

def isBull = adx >= adx_threshold and plusDI >= plus_di_threshold and plusDI > minusDI;
def isBear = adx >= adx_threshold and minusDI >= minus_di_threshold and minusDI > plusDI;
def state = if isBull then 1 else if isBear then -1 else 0;

def yyyy = GetYear(); def mm = GetMonth(); def dd = GetDayOfMonth(GetYYYYMMDD());
def hh = GetHour(); def mn = GetMinute();
def ts = yyyy * 100000000 + mm * 1000000 + dd * 10000 + hh * 100 + mn;

AddOrder(OrderType.BUY_TO_OPEN, yes, open, 1, Color.LIGHT_GREEN, Color.LIGHT_GREEN,
    name = "10x|" + ts + "|" + open + "|" + high + "|" + low + "|" + close + "|" + volume +
           "|" + state + "|" + plusDI + "|" + minusDI + "|" + adx);
AddOrder(OrderType.SELL_TO_CLOSE, yes, close, 1, Color.LIGHT_RED, Color.LIGHT_RED, name = "10x_close");
