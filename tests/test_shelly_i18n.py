"""Translate the real Shelly log template before formatting the status code."""
import ast
from pathlib import Path
from types import SimpleNamespace
import unittest

ROOT = Path(__file__).resolve().parents[1]


class ShellyTranslationTests(unittest.TestCase):
    def test_http_status_is_inserted_after_translation_lookup(self):
        source = (ROOT / 'plugins/shelly_cloud_integrator/__init__.py').read_text(encoding='utf-8')
        tree = ast.parse(source)
        candidates = [node for node in ast.walk(tree) if isinstance(node, ast.Call)
                      and isinstance(node.func, ast.Attribute) and node.func.attr == 'debug'
                      and len(node.args) == 2
                      and any(isinstance(part, ast.Constant) and part.value == 'Response from Shelly cloud: {}'
                              for part in ast.walk(node.args[1]))]
        self.assertEqual(len(candidates), 1)
        lookups = []
        def translate(message):
            lookups.append(message)
            return 'HTTP odpoved: {}'
        expression = ast.Expression(body=candidates[0].args[1])
        result = eval(compile(expression, 'shelly-log-message', 'eval'),
                      {'_': translate, 'response': SimpleNamespace(status_code=429)})
        self.assertEqual(lookups, ['Response from Shelly cloud: {}'])
        self.assertEqual(result, 'HTTP odpoved: 429')


if __name__ == '__main__':
    unittest.main()
