# OptionsR — TOS Export Strategy: Reversal Signals
# Payload: RS|<ts>|<o>|<h>|<l>|<c>|<rsi>|<bull_div>|<bear_div>|<bull_signal>|<bear_signal>

input rsi_length = 14;
input pivot_lookback = 5;
input oversold = 30;
input overbought = 70;

def rsi = RSI(price = close, length = rsi_length).RSI;

def priceLow = if low == Lowest(low, pivot_lookback) then low else Double.NaN;
def priceHigh = if high == Highest(high, pivot_lookback) then high else Double.NaN;
def rsiLow = if rsi == Lowest(rsi, pivot_lookback) then rsi else Double.NaN;
def rsiHigh = if rsi == Highest(rsi, pivot_lookback) then rsi else Double.NaN;

def bull_div = if !IsNaN(priceLow) and !IsNaN(rsiLow) and
    priceLow < GetValue(priceLow, pivot_lookback) and
    rsiLow > GetValue(rsiLow, pivot_lookback) then 1 else 0;

def bear_div = if !IsNaN(priceHigh) and !IsNaN(rsiHigh) and
    priceHigh > GetValue(priceHigh, pivot_lookback) and
    rsiHigh < GetValue(rsiHigh, pivot_lookback) then 1 else 0;

def bull_signal = if bull_div and rsi < oversold then 1 else 0;
def bear_signal = if bear_div and rsi > overbought then 1 else 0;

def yyyy = GetYear(); def mm = GetMonth(); def dd = GetDayOfMonth(GetYYYYMMDD());
def hh = GetHour(); def mn = GetMinute();
def ts = yyyy * 100000000 + mm * 1000000 + dd * 10000 + hh * 100 + mn;

AddOrder(OrderType.BUY_TO_OPEN, yes, open, 1, Color.MAGENTA, Color.MAGENTA,
    name = "RS|" + ts + "|" + open + "|" + high + "|" + low + "|" + close +
           "|" + rsi + "|" + bull_div + "|" + bear_div + "|" + bull_signal + "|" + bear_signal);
AddOrder(OrderType.SELL_TO_CLOSE, yes, close, 1, Color.GRAY, Color.GRAY, name = "RS_close");
