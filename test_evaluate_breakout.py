"""Tests for the fixed read-only comparison."""
import unittest

from evaluate_breakout import Candle, DAY, backtest, breakout, exit_price


class BreakoutTests(unittest.TestCase):
    def test_trend_filter_pauses_breakout_below_falling_average(self):
        prices=[200]*30+[100]*20+[101]
        self.assertTrue(breakout(prices))
        self.assertFalse(breakout(prices,filtered=True))
        self.assertTrue(breakout(list(range(100,151)),filtered=True))

    def test_conservative_stop_before_target_in_same_bar(self):
        self.assertEqual(exit_price(Candle(0,100,104,98,101),98.5,103),(98.5,"stop"))
        self.assertEqual(exit_price(Candle(0,95,104,93,101),98.5,103),(95,"gap_stop"))

    def test_entry_uses_next_open_and_never_makes_simulated_buy_before_signal(self):
        prefix=[Candle(DAY*i,100,101,99,100) for i in range(50)]
        breakout_day=Candle(50*DAY,100,104,99,103)
        next_bar=Candle(51*DAY,110,114,109,112)
        no_front_running=backtest([*prefix,breakout_day],50*DAY,51*DAY)
        self.assertEqual(no_front_running["filled_entries"],0)
        result=backtest([*prefix,breakout_day,next_bar],50*DAY,52*DAY,fee=0,slip=0)
        self.assertEqual(result["closed_trades"],1)
        self.assertAlmostEqual(result["realized_usdt"],.45)
