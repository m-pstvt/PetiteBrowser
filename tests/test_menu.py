import importlib.util
from pathlib import Path


_SPEC = importlib.util.spec_from_file_location("menu_tool", Path(__file__).parents[1] / "tools" / "menu.py")
_MODULE = importlib.util.module_from_spec(_SPEC)
assert _SPEC.loader is not None
_SPEC.loader.exec_module(_MODULE)
humanize_geometry = _MODULE.humanize_geometry


def test_humanize_geometry_keeps_tree_indentation_and_text():
    raw = """# Example — viewport content geometry

[session:s1] [page:p1] [revision:1]
[coordinates:document pixels; controls/navigation/overlays omitted]

- `ul` [visible; x:108, y:830, w:466, h:28]
  - `li` [visible; x:108, y:834, w:56, h:24]
    - `group` [visible; x:108, y:846, w:1, h:1] Attribution
    - `group` [visible; x:108, y:834, w:56, h:24] World
  - `ul` [visible; x:108, y:900, w:466, h:28] [repeating:items:4; core:text]
"""

    assert humanize_geometry(raw) == """# Example — viewport content geometry


- ul
  - li
    - Attribution
    - World
  - ul [repeating:items:4; core:text]
"""
