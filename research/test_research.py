import unittest
from research import HOUR, samples, train, replay


class ResearchTests(unittest.TestCase):
    def setUp(self):
        self.candles = [(i*HOUR, 100+i*.2, 100+i*.2, 10.0) for i in range(120)]

    def test_outcome_is_four_hours_after_entry(self):
        rows = list(samples("TEST",self.candles,.001,.0005))
        self.assertTrue(rows)
        self.assertTrue(all(r["exit"]-r["entry"]==4*HOUR for r in rows))

    def test_future_price_changes_label_not_features(self):
        first = next(samples("TEST",self.candles,.001,.0005))
        i = first["exit"]//HOUR
        self.candles[i] = (i*HOUR, 90, 90, 10)
        later = next(samples("TEST",self.candles,.001,.0005))
        self.assertEqual(first["x"],later["x"])
        self.assertNotEqual(first["net"],later["net"])

    def test_costs_and_cash_baseline(self):
        a = list(samples("A",self.candles,.001,.0005))
        b = list(samples("A",self.candles,0,0))
        self.assertTrue(all(x["net"]<y["net"] for x,y in zip(a,b)))
        self.assertEqual(replay(a,lambda r:False)["net_usdt"],0)

    def test_train_returns_probability(self):
        _, score = train(list(samples("A",self.candles,.001,.0005)))
        r = next(samples("A",self.candles,.001,.0005))
        self.assertTrue(0 < score(r) < 1)


if __name__ == "__main__":
    unittest.main()
