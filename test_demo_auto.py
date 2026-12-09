from contextlib import closing
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock

import demo_auto as a
from tradebot import init_db


class AutoTests(unittest.TestCase):
    def setUp(self):
        scratch=tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.path=Path(scratch.name)/"auto.sqlite"
        self.db=init_db(self.path)
        self.addCleanup(self.db.close)
        self.auto=a.DemoAuto(True,self.path)
        self.now=24*a.DAY_MS+123

    def proof(self):
        with self.db:
            self.db.execute("INSERT INTO events(action,outcome) VALUES ('protection_verified','test')")

    def candles(self):
        return [[i*a.DAY_MS, "0", "0", "0", "11" if i==23 else "10", "0",
                 (i+1)*a.DAY_MS-1] for i in range(3,24)]

    def test_off_and_unverified_are_safe(self):
        market=Mock()
        self.auto.once(self.db,market=market)
        self.assertFalse(self.auto.set(self.db,True,True)[0])
        self.assertFalse(self.auto.state(self.db)["auto"])
        market.assert_not_called()

    def test_can_arm_only_with_proof_and_acknowledgment(self):
        self.proof()
        self.assertFalse(self.auto.set(self.db,True)[0])
        self.assertTrue(self.auto.set(self.db,True,True)[0])
        self.assertTrue(self.auto.state(self.db)["auto"])
        self.assertTrue(self.auto.set(self.db,False)[0])
        self.assertFalse(self.auto.state(self.db)["auto"])

    def test_breakout_submits_once_even_across_instances(self):
        self.proof()
        market=Mock(return_value=self.candles())
        plan=Mock(return_value={"stub":True})
        place=Mock()
        refresh=Mock()
        creds=Mock(return_value=("dummy","dummy"))
        for eng in (self.auto,a.DemoAuto(True,self.path)):
            eng.set(self.db,True,True)
            eng.once(self.db,market,plan,place,refresh,creds,self.now)
        self.assertEqual(place.call_count,1)
        self.assertEqual(refresh.call_count,1)

    def test_never_uses_open_or_stale_candles(self):
        with self.assertRaises(ValueError):
            a.signal(self.candles(),self.now+a.DAY_MS)
        candles=self.candles()
        candles[-1][4]="10"
        self.assertFalse(a.signal(candles,self.now)[1])
