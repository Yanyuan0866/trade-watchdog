import datetime as dt, unittest, watchdog as w
ET = w.ET
def at(h, m, d=30): return dt.datetime(2026, 11, d, h, m, tzinfo=ET)
P = {'TQQQ': {'qty': 4.0, 'avg': 50.0, 'working': 0.0}}
no = lambda s: False

class T(unittest.TestCase):
    def test_stop(self):
        self.assertEqual(w.decide(at(11, 0), P, lambda s: 47.4, no)[0][0], 'TQQQ')
        self.assertEqual(w.decide(at(11, 0), P, lambda s: 47.6, no), [])
    def test_eod_full_and_half_day(self):
        self.assertEqual(len(w.decide(at(15, 57), P, lambda s: 50.0, no)), 1)
        self.assertEqual(w.decide(at(15, 56), P, lambda s: 50.0, no), [])
        self.assertEqual(len(w.decide(at(12, 57, d=27), P, lambda s: 50.0, no)), 1)
    def test_eod_without_price(self):
        self.assertEqual(len(w.decide(at(15, 58), P, lambda s: None, no)), 1)
    def test_working_sell_blocks(self):
        self.assertEqual(w.decide(at(15, 58), P, lambda s: 40.0, lambda s: True), [])
    def test_flat(self):
        self.assertEqual(w.decide(at(15, 58), {'TQQQ': {'qty': 0.0, 'avg': None, 'working': 0.0}}, lambda s: 1, no), [])

if __name__ == '__main__': unittest.main()
