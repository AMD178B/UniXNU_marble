"""Host-only compiler and output paths shared by the board test scripts."""
import os
from pathlib import Path
import sys

LINUX = sys.platform.startswith("linux")
CLANG_PREFIX = [] if LINUX else ["xcrun"]
_default = Path(__file__).resolve().parents[4] / "outputs/UniXNU_marble"
HOST_TESTS = Path(os.environ.get("MARBLE_OUTPUT", _default)) / "build/host-tests"
