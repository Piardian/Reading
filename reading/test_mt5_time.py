import unittest
from mt5_time import WINTER_START,WINTER_END,quote_clock_offset,normalize_closed_rates

class ClockTests(unittest.TestCase):
    def test_api_epoch_is_native_utc(self):
        now=1700000000000
        self.assertEqual(quote_clock_offset(now-100,now),0)
        self.assertIsNone(quote_clock_offset(now-30000,now))
    def test_cached_two_hour_old_quote_cannot_masquerade_as_native_utc(self):
        now=1700000000000
        self.assertEqual(quote_clock_offset(now,now),0)
    def test_dynamic_offset_is_not_bound_to_the5ers_calendar(self):
        for now in [WINTER_START+1, 1700000000000, WINTER_END-1]:
            self.assertEqual(quote_clock_offset(now,now),0)
    def test_only_closed_winter_history_and_original_ohlc(self):
        start=1700000000000
        raw=[{'time':(start+i*60000)//1000,'open':100,'high':102,'low':99,'close':101} for i in range(-1,22)]
        bars=normalize_closed_rates(raw,60000,0,start+20*60000)
        self.assertEqual(len(bars),21)
        self.assertEqual(bars[0]['timestamp'],start-60000)
        self.assertEqual(bars[-1]['timestamp'],start+19*60000)
        changed=raw+[{'time':(start+30*60000)//1000,'open':999,'high':1000,'low':998,'close':999}]
        self.assertEqual(bars,normalize_closed_rates(changed,60000,0,start+20*60000))
    def test_short_history_does_not_create_bars(self):
        with self.assertRaises(ValueError):normalize_closed_rates([],60000,7200000,1700000000000+86400000)

if __name__=='__main__':unittest.main()
