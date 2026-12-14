import unittest
from simulate import *
class Check(unittest.TestCase):
    def test_detector(self):
        self.assertTrue(advise([1,0,0,0,0]*40,False))
        self.assertFalse(advise(([1]*10+[0]*40)*4,True))
        self.assertFalse(advise([0]*200,True))
    def test_xor(self):
        path=[[True,False,False]]*N
        self.assertEqual(run(path,'fixed_2plus1')['on_pct'],100)
        self.assertEqual(run(path,'no_fec')['on_pct'],50)
        self.assertEqual(run([[True,True,False]]*N,'fixed_2plus1')['on_pct'],0)
    def test_controls(self):
        for s in SCENES:
            p=list(trace(s,7))
            a,b,c=[run(p,m) for m in MODES]
            self.assertEqual(a['wire_kbps'],432)
            self.assertEqual(b['wire_kbps'],648)
            self.assertLessEqual(c['wire_kbps'],648)
            self.assertLessEqual(c['on_pct'],b['on_pct'])
            self.assertGreaterEqual(c['on_pct'],a['on_pct'])
            if s in ('out50','out100'):
                self.assertEqual(a['raw_pct'],20)
                self.assertEqual(c['repairs'],120)
            if s=='iid20':
                self.assertAlmostEqual(b['on_pct'],92.8,delta=1.5)
if __name__=='__main__': unittest.main()
