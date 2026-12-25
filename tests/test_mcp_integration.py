"""Run plugin-owned OSPy integration cases without sharing global test state."""
import importlib.util
import os
from pathlib import Path
import re
import subprocess
import sys
import unittest

ROOT=Path(__file__).resolve().parents[1]

class MCPIntegrationTests(unittest.TestCase):
    def test_native_ospy_lifecycle_ui_and_adapters(self):
        core=Path(os.environ.get('OSPY_CORE_ROOT',str(ROOT.parent/'OSPy'))).resolve()
        if not (core/'tests/test_support.py').is_file():
            self.skipTest('Set OSPY_CORE_ROOT to an OSPy source checkout for integration tests')
        if importlib.util.find_spec('mcp') is None:
            self.skipTest('Install the MCP plugin requirements for integration tests')
        environment=dict(os.environ,OSPY_CORE_ROOT=str(core),OSPY_PLUGIN_ROOTS=str(ROOT/'plugins'),PYTHONIOENCODING='utf-8')
        # The isolated Windows run exceeded 330 seconds; keep Linux at 180.
        result=subprocess.run([sys.executable,str(ROOT/'tests/mcp_integration_cases.py'),'-v'],cwd=core,
            env=environment,text=True,encoding='utf-8',errors='replace',capture_output=True,timeout=600 if os.name == "nt" else 180)
        self.assertEqual(result.returncode,0,result.stdout+'\n'+result.stderr)
        summary=re.search(r'Ran (\d+) tests? in [^\n]+',result.stderr)
        self.assertIsNotNone(summary,result.stderr)
        print('MCP plugin integration: '+summary[0]+'; passed in isolated OSPy process.')

if __name__=='__main__':unittest.main()
