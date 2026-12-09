import importlib.util
import unittest
from pathlib import Path

spec = importlib.util.spec_from_file_location('krea2_tune', Path(__file__).parents[1] / 'scripts/krea2_tune.py')
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)

class GraphTests(unittest.TestCase):
    def test_requested_parameters_are_in_graph(self):
        g = m.graph('input.jpg', 42, 1760, 992, 0.15, 'snow')
        self.assertEqual(g['5']['inputs']['width'], 1760)
        self.assertEqual(g['5']['inputs']['height'], 992)
        self.assertEqual(g['9']['inputs']['denoise'], 0.15)
        self.assertEqual(g['9']['inputs']['seed'], 42)
        self.assertEqual(g['7']['inputs']['text'], 'snow')
        self.assertEqual(g['2']['inputs']['type'], 'krea2')
        self.assertEqual(g['9']['inputs']['cfg'], 1.0)

if __name__ == '__main__':
    unittest.main()
