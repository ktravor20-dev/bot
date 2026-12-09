"""Verify no future OHLC data enters features and boosted training runs."""
import unittest
from cycle_research import DAY,PAIRS,START,candidates,stumps,evaluate


class CycleTest(unittest.TestCase):
    def setUp(self):
        self.candles={pair:[(START+i*DAY,100+i,101+i,99+i,100+i,100+i)
                            for i in range(120)] for pair in PAIRS}

    def test_exit_changes_label_not_inputs(self):
        row=next(candidates(self.candles))
        i=(row['exit']-START)//DAY
        t,_,h,l,c,v=self.candles[row['pair']][i]
        self.candles[row['pair']][i]=(t,h,h,l,c,v)
        other=next(candidates(self.candles))
        self.assertEqual(row['x'],other['x'])
        self.assertNotEqual(row['net'],other['net'])

    def test_boosted_model_fits_signal(self):
        data=[{'x':[float(i)],'net':float(i)/10000} for i in range(160)]
        predict=stumps(data)
        self.assertGreater(predict(data[-1]),predict(data[0]))

    def test_stress_uses_same_decisions(self):
        rows=list(candidates(self.candles))
        row=evaluate(rows,{'take':lambda x:True})['take']
        self.assertEqual(row['standard']['trades'],row['stress']['trades'])
        self.assertLess(row['stress']['net_usdt'],row['standard']['net_usdt'])


if __name__=='__main__':
    unittest.main()
