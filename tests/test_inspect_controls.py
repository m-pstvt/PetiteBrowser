import importlib.util
from pathlib import Path


def test_inspect_controls_script_loads_without_optional_dependencies():
    script = Path(__file__).parents[1] / "tools" / "inspectControls.py"
    spec = importlib.util.spec_from_file_location("inspect_controls", script)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    assert module.header_value({"x-page-id": "p_1"}, "X-Page-Id") == "p_1"
