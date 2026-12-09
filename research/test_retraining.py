"""Regression checks for chronological purging and cost stress."""
import unittest
from retraining import DAY, training_slice, collect, metrics


class RetrainingTest(unittest.TestCase):
    def test_window_excludes_old_and_overlapping_labels(self):
        cutoff=400*DAY
        older={'entry':20*DAY,'exit':21*DAY}
        recent={'entry':39*DAY,'exit':40*DAY}
        overlap={'entry':399*DAY,'exit':400*DAY}
        self.assertEqual(training_slice([older,recent,overlap],cutoff),[older,recent])
        self.assertEqual(training_slice([older,recent,overlap],cutoff,True),[recent])

    def test_costs_same_trades(self):
        rows=[{'entry':1,'net':.01},{'entry':2,'net':-.002}]
        picked=collect(rows,lambda r:r['net'])
        r=metrics(picked)
        self.assertEqual(r['standard']['trades'],r['stressed']['trades'])
        self.assertLess(r['stressed']['net_usdt'],r['standard']['net_usdt'])


if __name__=='__main__':
    unittest.main()
