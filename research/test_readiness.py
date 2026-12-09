"""Check the review cannot confuse an empty, stale or fragile trial for readiness."""
from decimal import Decimal
from pathlib import Path
import tempfile
import unittest

from compare_forward import ARMS, DAY, PAIRS, connect
from readiness import review, stressed_trade


class ReadinessTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db=connect(Path(tmp.name)/'comparison_test.sqlite')
        self.addCleanup(self.db.close)
        self.first=DAY*20000
        self.now=self.first+60*DAY+3600000

    def fill(self,pnl):
        self.db.executemany('INSERT INTO settings VALUES (?,?)',
                            [('activated_at',str(self.first)),('heartbeat',str(self.now))])
        self.db.executemany('INSERT INTO depths VALUES (?,?,?,?)',
                            [(p,self.now,'2','{}') for p in PAIRS])
        for day in range(self.first,self.first+60*DAY,DAY):
            for arm in ARMS:
                self.db.executemany('INSERT INTO decisions VALUES (?,?,?,?,?,?)',
                    [(pair,day,arm,day,'SKIP_RULE',None) for pair in PAIRS])
                self.db.execute('INSERT INTO fills VALUES (?,?,?,?,?,?,?,?,?)',
                    (PAIRS[0],day,arm,day,'1','.02',day+DAY,'.02',pnl))
        self.db.commit()

    def test_empty_holds(self):
        r=review(self.db,self.now)
        self.assertFalse(r['orders_allowed'])
        self.assertTrue(all(x['verdict']=='HOLD' for x in r['arms'].values()))

    def test_cost_rejects_positive_but_fragile_result(self):
        self.fill('.01')
        r=review(self.db,self.now)['arms']['ridge']
        self.assertGreater(Decimal(r['net_usdt']),0)
        self.assertLess(Decimal(r['stressed_usdt']),0)
        self.assertEqual(r['verdict'],'HOLD')
        self.assertLess(stressed_trade('.01'),Decimal('.01'))

    def test_healthy_winner_is_review_only_and_stale_blocks(self):
        self.fill('.50')
        r=review(self.db,self.now)
        self.assertFalse(r['orders_allowed'])
        self.assertEqual(r['arms']['ridge']['verdict'],'REVIEW_FOR_DEMO_ONLY')
        self.assertEqual(review(self.db,self.now+300000)['arms']['ridge']['verdict'],'HOLD')

    def test_missing_paired_days_and_overdue_exit_block(self):
        self.fill('.50')
        self.db.execute("DELETE FROM decisions WHERE arm='breakout' AND pair='BTCUSDT'")
        self.db.execute("UPDATE fills SET closed_at=NULL WHERE arm='ridge' AND day=?",(self.first,))
        r=review(self.db,self.now)
        self.assertEqual(r['paired_coverage_pct'],'80.00')
        self.assertIn('overdue simulated exit',r['arms']['ridge']['reasons'])
        self.assertEqual(r['arms']['ridge']['verdict'],'HOLD')


if __name__=='__main__':
    unittest.main()
