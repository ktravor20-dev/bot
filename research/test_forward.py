"""Verify simulation safety, accounting, deduplication and report-only access."""
from contextlib import closing
from decimal import Decimal
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from forward import DAY, SIZE, apply_book, buy, connect, normalize, sell, status


def book(bid='99.9',ask='100',size='1'):
    return {'lastUpdateId':42,'bids':[[bid,size]],'asks':[[ask,size]]}


class ForwardTest(unittest.TestCase):
    def setUp(self):
        self.dir=tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.path=Path(self.dir.name)/'shadow.sqlite'
        self.db=connect(self.path)
        self.addCleanup(self.db.close)
        self.window=DAY*10000

    def test_simulated_entry_exit_and_duplicate(self):
        at=self.window+1000
        for _ in range(2):
            apply_book(self.db,'BTCUSDT',at,book(),at,self.window,.01)
        self.assertEqual(self.db.execute('SELECT count(*) FROM trades').fetchone()[0],1)
        self.assertEqual(self.db.execute('SELECT count(*) FROM decisions').fetchone()[0],1)
        expected=Decimal(self.db.execute('SELECT quantity FROM trades').fetchone()[0])
        apply_book(self.db,'BTCUSDT',at+DAY,book('108','108.1'),at+DAY)
        net,proceeds=self.db.execute('SELECT net,proceeds FROM trades').fetchone()
        self.assertGreater(Decimal(net),0)
        self.assertAlmostEqual(float(Decimal(proceeds)-SIZE),float(Decimal(net)))
        self.assertAlmostEqual(float(sell(normalize(book('108','108.1'))[0],expected)[0]),float(Decimal(proceeds)))
        self.assertEqual(status(self.db)['open_simulated'],0)

    def test_stale_crossed_and_thin_depth_fails_closed(self):
        with self.assertRaises(ValueError):
            apply_book(self.db,'BTCUSDT',self.window,book(),self.window+10000,self.window,.01)
        with self.assertRaises(ValueError):
            normalize(book('100','100'))
        with self.assertRaises(ValueError):
            normalize(book('Infinity'))
        with self.assertRaises(ValueError):
            buy(normalize(book(size='0.01'))[1],SIZE)
        self.assertEqual(self.db.execute('SELECT count(*) FROM trades').fetchone()[0],0)

    def test_wide_spread_and_late_entry(self):
        apply_book(self.db,'BTCUSDT',self.window,book('98','100'),self.window,self.window,.01)
        self.assertEqual(self.db.execute('SELECT result FROM decisions').fetchone()[0],'SKIP')
        late=self.window+3600000
        apply_book(self.db,'ETHUSDT',late,book(),late,self.window,.01)
        self.assertEqual(self.db.execute('SELECT count(*) FROM decisions').fetchone()[0],1)

    def test_insufficient_exit_depth_retains_position(self):
        apply_book(self.db,'BTCUSDT',self.window,book(),self.window,self.window,.01)
        at=self.window+DAY
        apply_book(self.db,'BTCUSDT',at,book(size='0.01'),at)
        self.assertEqual(status(self.db)['open_simulated'],1)
        self.assertEqual(self.db.execute('SELECT stage FROM errors').fetchone()[0],'exit')

    def test_report_cli_does_not_create_database(self):
        out=subprocess.check_output([sys.executable,str(Path(__file__).with_name('forward.py')),'report','--db',str(self.path)])
        self.assertEqual(json.loads(out)['mode'],'SIMULATION_ONLY')
        missing=self.path.with_name('missing.sqlite')
        result=subprocess.run([sys.executable,str(Path(__file__).with_name('forward.py')),'report','--db',str(missing)],
                              capture_output=True)
        self.assertNotEqual(result.returncode,0)
        self.assertFalse(missing.exists())


if __name__=='__main__':
    unittest.main()
