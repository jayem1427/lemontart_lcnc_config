"""Server tests run against DemoService through aiohttp's test client.

No pytest plugin is needed: each test is a plain function that drives a
coroutine with ``run(...)``. The helpers live in ``server_harness.py`` (a
unique module name, so it cannot collide with another test folder's conftest).
"""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:  # allow running without `pip install -e .`
    sys.path.insert(0, str(ROOT))
HERE = str(Path(__file__).resolve().parent)
if HERE not in sys.path:
    sys.path.insert(0, HERE)
