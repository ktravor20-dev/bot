"""Test symmetry, time windows and safe independent shadow accounting."""
from decimal import Decimal
from pathlib import Path
import tempfile
import unittest

from compare_forward import DAY, PAIRS, apply_pair, arms, candles, connect, report


def book(bid='99.9',ask='100'):
    return {'lastUpdateId':17,'bids':[[bid,'4']],'asks':[[ask,'4']]}


class ComparisonTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db=connect(Path(tmp.name)/'comparison_test.sqlite')
        self.addCleanup(self.db.close)
        self.day=DAY*10000
        self.both={'ridge':(True,.003),'breakout':(True,None)}

    def test_both_get_identical_prices_and_restart_does_not_duplicate(self):
        for _ in range(2):
            apply_pair(self.db,'BTCUSDT',self.day,book(),self.day,self.day,self.both)
        entries=self.db.execute('SELECT entry_at,qty,entry_fee FROM fills').fetchall()
        self.assertEqual(len(entries),2)
        self.assertEqual(entries[0],entries[1])
        at=self.day+DAY
        apply_pair(self.db,'BTCUSDT',at,book('103','103.1'),at)
        r=report(self.db)['arms']
        self.assertEqual(r['ridge']['simulated_net_usdt'],r['breakout']['simulated_net_usdt'])
        self.assertGreater(Decimal(r['ridge']['simulated_net_usdt']),0)

    def test_probe_cannot_open_or_close(self):
        apply_pair(self.db,'BTCUSDT',self.day,book(),self.day,self.day,self.both,probe=True)
        self.assertEqual(self.db.execute('SELECT count(*) FROM depths').fetchone()[0],1)
        r=report(self.db)
        self.assertEqual(r['arms']['ridge']['open'],0)
        self.assertFalse(r['sample_floor_met'])

    def test_wide_spread_and_skip_rule_stay_separate(self):
        choices={'ridge':(True,.003),'breakout':(False,None)}
        apply_pair(self.db,'BTCUSDT',self.day,book('98','100'),self.day,self.day,choices)
        d=dict(self.db.execute('SELECT arm,outcome FROM decisions'))
        self.assertEqual(d,{'ridge':'SKIP_SPREAD','breakout':'SKIP_RULE'})

    def test_future_bar_removed_from_both_arms(self):
        data=[[self.day+i*DAY,100,101,99,100,10,self.day+(i+1)*DAY-1]
              for i in range(-101,1)]
        data[-1][4]=5000
        closed=candles(data,self.day)
        self.assertEqual(closed[-1][4],100)
        decision=arms(closed,closed,lambda r:0.0)
        self.assertFalse(decision['breakout'][0])
        self.assertFalse(decision['ridge'][0])


if __name__=='__main__':
    unittest.main()
