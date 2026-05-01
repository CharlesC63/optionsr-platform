# OptionsR — TOS Export Strategy: Squeeze Ultra
# Payload: SQU|<ts>|<o>|<h>|<l>|<c>|<bb_upper>|<bb_lower>|<kc_upper>|<kc_lower>|<sq_type>|<momentum>
# sq_type: 0=none, 1=low, 2=mid, 3=high compression

input length = 20;
input bb_mult = 2.0;
input kc_mult_low = 2.0;
input kc_mult_mid = 1.5;
input kc_mult_high = 1.0;

def basis = SimpleMovingAvg(close, length);
def dev = StDev(close, length);
def bbUpper = basis + bb_mult * dev;
def bbLower = basis - bb_mult * dev;

def tr = TrueRange(high, close, low);
def atr = SimpleMovingAvg(tr, length);
def kcUpperLow = basis + kc_mult_low * atr;
def kcLowerLow = basis - kc_mult_low * atr;
def kcUpperMid = basis + kc_mult_mid * atr;
def kcLowerMid = basis - kc_mult_mid * atr;
def kcUpperHigh = basis + kc_mult_high * atr;
def kcLowerHigh = basis - kc_mult_high * atr;

def isHigh = bbUpper < kcUpperHigh and bbLower > kcLowerHigh;
def isMid  = !isHigh and bbUpper < kcUpperMid and bbLower > kcLowerMid;
def isLow  = !isHigh and !isMid and bbUpper < kcUpperLow and bbLower > kcLowerLow;
def squeezeType = if isHigh then 3 else if isMid then 2 else if isLow then 1 else 0;

def midPoint = (Highest(high, length) + Lowest(low, length)) / 2;
def avgClose = SimpleMovingAvg(close, length);
def momentum = LinearRegression(close - (midPoint + avgClose) / 2, length);

def yyyy = GetYear(); def mm = GetMonth(); def dd = GetDayOfMonth(GetYYYYMMDD());
def hr = GetHour(); def mn = GetMinute();
def ts = yyyy * 100000000 + mm * 1000000 + dd * 10000 + hr * 100 + mn;

AddOrder(OrderType.BUY_TO_OPEN, yes, open, 1, Color.ORANGE, Color.ORANGE,
    name = "SQU|" + ts + "|" + open + "|" + high + "|" + low + "|" + close +
           "|" + bbUpper + "|" + bbLower + "|" + kcUpperLow + "|" + kcLowerLow +
           "|" + squeezeType + "|" + momentum);
AddOrder(OrderType.SELL_TO_CLOSE, yes, close, 1, Color.GRAY, Color.GRAY, name = "SQU_close");
