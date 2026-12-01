"""Load a version's lambda_function.py under a distinct module name.

v1/ and v2/ both define lambda_function.py (the name Lambda's handler setting
expects), so a plain `import lambda_function` cannot tell them apart.
"""

import importlib.util
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# Shared modules (storage, agent, tools ...) live at the repo root.
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def load_handler(version: str):
    name = f"lambda_{version}"
    spec = importlib.util.spec_from_file_location(name, ROOT / version / "lambda_function.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module
