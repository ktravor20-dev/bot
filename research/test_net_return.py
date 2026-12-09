"""Tests for chronological separation and cost treatment."""
import unittest
from net_return import BAR, before, between, fit, make_samples, solve, stressed


class NetReturnTests(unittest.TestCase):
    def test_temporal_boundary(self):
        rows=[dict(entry=1,exit=9),dict(entry=8,exit=12),dict(entry=10,exit=20)]
        self.assertEqual(before(rows,10),rows[:1])
        self.assertEqual(between(rows,10,20),rows[2:])

    def test_future_open_does_not_change_features(self):
        candles=[(i*BAR,100+i/10,100+i/10,10) for i in range(250)]
        r=next(make_samples('X',candles))
        i=r['exit']//BAR
        t,_,c,v=candles[i]
        candles[i]=(t,90,c,v)
        s=next(make_samples('X',candles))
        self.assertEqual(r['x'],s['x'])
        self.assertNotEqual(r['net'],s['net'])

    def test_ridge_and_stress(self):
        rows=[dict(x=[float(i)],net=.01*i) for i in range(10)]
        model=fit(rows,.01)
        self.assertGreater(model(rows[-1]),model(rows[0]))
        self.assertLess(stressed(rows[-1])['net'],rows[-1]['net'])
        self.assertEqual(solve([[2.,0.],[0.,3.]],[4.,9.]),[2.,3.])


if __name__=='__main__':
    unittest.main()
