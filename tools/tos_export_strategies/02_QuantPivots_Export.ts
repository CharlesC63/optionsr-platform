# OptionsR — TOS Export Strategy: Quant Pivots
# Payload: QP|<ts>|<o>|<h>|<l>|<c>|<pivot>|<r1>|<s1>|<r2>|<s2>|<at_r1>|<at_s1>

input pivot_period = AggregationPeriod.DAY;

def prevH = high(period = pivot_period)[1];
def prevL = low(period = pivot_period)[1];
def prevC = close(period = pivot_period)[1];

def pivot = (prevH + prevL + prevC) / 3;
def r1 = 2 * pivot - prevL;
def s1 = 2 * pivot - prevH;
def r2 = pivot + (prevH - prevL);
def s2 = pivot - (prevH - prevL);

def at_r1 = if AbsValue(close - r1) / r1 < 0.0005 then 1 else 0;
def at_s1 = if AbsValue(close - s1) / s1 < 0.0005 then 1 else 0;

def yyyy = GetYear(); def mm = GetMonth(); def dd = GetDayOfMonth(GetYYYYMMDD());
def hh = GetHour(); def mn = GetMinute();
def ts = yyyy * 100000000 + mm * 1000000 + dd * 10000 + hh * 100 + mn;

AddOrder(OrderType.BUY_TO_OPEN, yes, open, 1, Color.CYAN, Color.CYAN,
    name = "QP|" + ts + "|" + open + "|" + high + "|" + low + "|" + close +
           "|" + pivot + "|" + r1 + "|" + s1 + "|" + r2 + "|" + s2 +
           "|" + at_r1 + "|" + at_s1);
AddOrder(OrderType.SELL_TO_CLOSE, yes, close, 1, Color.GRAY, Color.GRAY, name = "QP_close");
