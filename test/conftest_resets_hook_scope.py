"""Per-test resets of process-global ``kiro_crew.hook_scope`` state.

Part of ``test/conftest.py``, which imports and re-binds these names so pytest registers
each fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard


@per_test_guard
def _forget_hook_scope_projects():
    """Drop the project lookup a dashboard test hands ``kiro_crew.hook_scope``.

    ``install_hook_scope_projects`` stores a closure over that test's
    ``DashboardState`` in ``_project_resolver``, so a later folder-scoped hook test
    would read the earlier test's slots. The logged-miss set goes with it, so each
    test sees its own first miss logged.
    """
    yield
    scope = sys.modules.get("kiro_crew.hook_scope")
    if scope is not None:
        scope._project_resolver = None
        scope._root_resolver = None
        scope._LOGGED_MISSES.clear()
