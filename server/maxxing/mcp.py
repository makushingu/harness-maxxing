"""Settings -> MCP: the MCP servers Harness gives to its turns - the list, their state, signing in to them.

The list and the sign-ins are kept by the MCP STORE (`engines.mcp_store()`: docs/dev/ENGINES.md, "The MCP store"),
not by this module: importing it gives the store itself (`servers()`, `add()`, `remove()`, `check()`,
`login_start()`, `export()`, `McpError`...). Today the store is the one Claude Code keeps (engines/claude_mcp.py);
with no engine that keeps one, a call fails with the reason (`engines.McpUnavailable`), never with an empty list.
"""
from __future__ import annotations

import sys
import types


def _resolve():
    from maxxing import engines
    return engines.mcp_store()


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
    sys.modules[__name__] = _resolve()                    # the store itself: `from maxxing import mcp` is it
except Exception:  # noqa: BLE001 - asked again at the first use
    _later = _Later(__name__, __doc__)
    _later.__dict__.update({k: v for k, v in sys.modules[__name__].__dict__.items() if k.startswith("__")})
    sys.modules[__name__] = _later
