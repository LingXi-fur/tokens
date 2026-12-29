"""Process-wide cache isolation for the test suite.

Imported from ``tests/__init__.py`` and from every ``tests/test_*.py`` module,
so it runs both under package imports and under
``python -m unittest discover -s tests`` where modules are imported as
``test_*``. Repeated imports are harmless.
"""
import atexit
import os
import shutil
import sys
import tempfile
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from tokens_cli import config  # noqa: E402


def install():
    # Dates in fixtures are UTC-based.  Pin the process zone so the suite does
    # not depend on whether the host exposes a named local zone (Windows and
    # some macOS runners do not), which also keeps disk/memo reuse enabled.
    config.TZ = ZoneInfo("UTC")
    # Never invoke external quota CLIs (such as `agy usage`) from unrelated tests.
    os.environ.setdefault("TOKENS_QUOTA_DISABLE_CLI", "1")
    # Never inherit a host user's custom pricing overrides file during tests.
    os.environ.pop("TOKENS_PRICING_OVERRIDES_FILE", None)
    if getattr(config, "_TOKENS_TEST_CACHE_DIR", None):
        return
    cache_dir = tempfile.mkdtemp(prefix="tokens-tests-cache-")
    cache_name = os.path.basename(config.CACHE_FILE) or "records-v8.json"
    config.CACHE_DIR = cache_dir
    config.CACHE_FILE = os.path.join(cache_dir, cache_name)
    config._TOKENS_TEST_CACHE_DIR = cache_dir
    # Never read a developer's real ~/.pi/agent directory during tests.
    pi_empty_dir = os.path.join(cache_dir, "pi-agent-empty")
    os.environ.setdefault("PI_CODING_AGENT_DIR", pi_empty_dir)
    config.PI_SESSIONS_DIR = os.path.join(pi_empty_dir, "sessions")
    # Never read a developer's real ~/.qwen directory during tests.
    qwen_empty_dir = os.path.join(cache_dir, "qwen-empty")
    os.environ.setdefault("TOKENS_QWEN_DIR", qwen_empty_dir)
    os.environ.setdefault("QWEN_HOME", qwen_empty_dir)
    config.QWEN_TMP_DIR = os.path.join(qwen_empty_dir, "tmp")
    # Never read a developer's real ~/.claude-code-router/app-data/usage.sqlite during tests.
    ccr_empty_db = os.path.join(cache_dir, "ccr-empty", "usage.sqlite")
    os.environ.setdefault("TOKENS_CCR_DB", ccr_empty_db)
    os.environ.pop("TOKENS_CCR_INCLUDE_ANTHROPIC", None)
    atexit.register(shutil.rmtree, cache_dir, ignore_errors=True)


install()
