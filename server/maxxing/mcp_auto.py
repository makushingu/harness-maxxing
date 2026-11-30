"""The MCP servers a turn is given (not all of them at every call: each one costs prompt tokens): `plan()`,
`candidates()`, what a topic used... - the part of the MCP store that chooses (`engines.mcp_store().auto`,
docs/dev/ENGINES.md, "The MCP store"). Stdlib only: imported by the turn runner.
"""
from __future__ import annotations

import sys
import types


def _resolve():
    from maxxing import engines
    return engines.mcp_store().auto


class _Later(types.ModuleType):
    """Stands for the store while it cannot be given (no engine keeps one, or the engines are still loading): every
    use asks again, and fails with the reason."""

    def __getattr__(self, name: str):
        if name.startswith("__"):
            raise AttributeError(name)
        real = _resolve()                                 # raises engines.McpUnavailable with the reason
        sys.modules[self.__name__] = real
        return getattr(real, name)


try:
    sys.modules[__name__] = _resolve()                    # the store itself: `from maxxing import mcp_auto` is it
except Exception:  # noqa: BLE001 - asked again at the first use
    _later = _Later(__name__, __doc__)
    _later.__dict__.update({k: v for k, v in sys.modules[__name__].__dict__.items() if k.startswith("__")})
    sys.modules[__name__] = _later
