import importlib.util
from pathlib import Path


def test_check_output_script_loads_without_optional_dependencies():
    script = Path(__file__).parents[1] / "tools" / "check_output.py"
    spec = importlib.util.spec_from_file_location("check_output", script)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    assert module.request.__name__ == "request"
