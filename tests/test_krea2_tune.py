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

    def test_reference_recipe_is_explicit(self):
        g = m.graph('input.jpg', 42, 1760, 992, 0.2, 'snow', 10, 'res_multistep', 3.1)
        self.assertEqual(g['9']['inputs']['steps'], 10)
        self.assertEqual(g['9']['inputs']['sampler_name'], 'res_multistep')
        self.assertEqual(g['9']['inputs']['scheduler'], 'simple')
        self.assertEqual(g['9']['inputs']['model'], ['12', 0])
        self.assertEqual(g['12']['inputs']['shift'], 3.1)
        baseline = m.graph('input.jpg', 42, 1760, 992, 0.2, 'snow')
        self.assertEqual(baseline['9']['inputs']['model'], ['1', 0])
        self.assertNotIn('12', baseline)

if __name__ == '__main__':
    unittest.main()
