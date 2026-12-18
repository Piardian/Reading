"""Timestamp handling for the MetaTrader5 Python API.

The Python API returns epoch timestamps for ``copy_rates*``/``copy_ticks*``.
They are preserved as UTC epoch values; no broker offset is applied a second
time. Raw values and retrieval time remain in the caller's provenance fields.
"""
from datetime import timezone
import math

# Compatibility names retained for older callers; no seasonal window is used.
WINTER_START=0
WINTER_END=2**63-1

POLICY='MT5_PYTHON_EPOCH_UTC_NO_SECOND_OFFSET'
SOURCE='MetaQuotes-Demo MT5 Python API epoch timestamp'

def quote_clock_offset(raw_ms,received_ms):
    if not isinstance(raw_ms,(int,float)) or not math.isfinite(raw_ms):return None
    # The API epoch is already UTC. A non-zero correction would double-adjust
    # a valid API timestamp and is therefore never returned.
    if -15000 <= received_ms-raw_ms <= 15000:
        return 0
    return None

def normalize_closed_rates(raw,interval_ms,offset_ms,now_ms):
    """Validate completed API bars while preserving their UTC epoch."""
    out=[]
    for row in raw:
        broker_stamp=int(row['time'])*1000
        stamp=broker_stamp-offset_ms
        if stamp+interval_ms>now_ms:continue
        bar={'timestamp':stamp,'broker_timestamp':broker_stamp,**{k:float(row[k]) for k in ['open','high','low','close']}}
        if not all(math.isfinite(v) for v in bar.values()):raise ValueError('NON_FINITE_CANDLE')
        if not 0<bar['low']<=min(bar['open'],bar['close'])<=max(bar['open'],bar['close'])<=bar['high']:
            raise ValueError('INVALID_CANDLE_OHLC')
        if out and stamp<=out[-1]['timestamp']:raise ValueError('CANDLE_ORDER_INVALID')
        out.append(bar)
    if len(out)<15:raise ValueError('INSUFFICIENT_CLOSED_BROKER_CANDLES')
    return out[-500:]
