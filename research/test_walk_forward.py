"""Check time-split safeguards and cost-stress math."""
import unittest
from walk_forward import split_window,with_stress_cost


class WalkForwardTest(unittest.TestCase):
    def test_excludes_overlap_from_training(self):
        good={"entry":1,"exit":9}
        overlap={"entry":2,"exit":10}
        first_test={"entry":10,"exit":14}
        beyond_test={"entry":15,"exit":21}
        self.assertEqual(split_window([good,overlap,first_test,beyond_test],10,20),
                         ([good],[first_test]))

    def test_higher_cost_reduces_return(self):
        r={"net":.01}
        self.assertLess(with_stress_cost(r)["net"],r["net"])
        self.assertEqual(r["net"],.01)


if __name__=="__main__":
    unittest.main()
