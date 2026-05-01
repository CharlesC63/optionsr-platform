# OptionsR — TOS Export Strategy: Ready Aim Fire
# Payload: RAF|<ts>|<o>|<h>|<l>|<c>|<f3>|<sc>|<major_long>|<major_short>|<minor_long>|<minor_short>

input stoch_length = 14;
input k_smooth = 3;
input tema_length = 7;
input major_threshold = 1.5;

def hh = Highest(high, stoch_length);
def ll = Lowest(low, stoch_length);
def kRaw = if hh == ll then 0 else (close - ll) / (hh - ll);
def kNorm = 2 * kRaw - 1;

script tema {
    input src = close;
    input n = 7;
    def e1 = ExpAverage(src, n);
    def e2 = ExpAverage(e1, n);
    def e3 = ExpAverage(e2, n);
    plot out = 3 * e1 - 3 * e2 + e3;
}
def k1 = tema(kNorm, tema_length);
def k2 = tema(k1, tema_length);

def k1c = if k1 >= 0.999 then 0.999 else if k1 <= -0.999 then -0.999 else k1;
def f1 = 0.5 * Log((1 + k1c) / (1 - k1c));
def f3 = tema(f1, tema_length);

def diff = k1 - k2;
def sc = if diff > 0 then 1 else if diff < 0 then -1 else 0;

def major_long = if f3 crosses above major_threshold then 1 else 0;
def major_short = if f3 crosses below -major_threshold then 1 else 0;
def minor_long = if sc[1] <= 0 and sc > 0 then 1 else 0;
def minor_short = if sc[1] >= 0 and sc < 0 then 1 else 0;

def yyyy = GetYear(); def mm = GetMonth(); def dd = GetDayOfMonth(GetYYYYMMDD());
def hr = GetHour(); def mn = GetMinute();
def ts = yyyy * 100000000 + mm * 1000000 + dd * 10000 + hr * 100 + mn;

AddOrder(OrderType.BUY_TO_OPEN, yes, open, 1, Color.YELLOW, Color.YELLOW,
    name = "RAF|" + ts + "|" + open + "|" + high + "|" + low + "|" + close +
           "|" + f3 + "|" + sc + "|" + major_long + "|" + major_short + "|" + minor_long + "|" + minor_short);
AddOrder(OrderType.SELL_TO_CLOSE, yes, close, 1, Color.GRAY, Color.GRAY, name = "RAF_close");
