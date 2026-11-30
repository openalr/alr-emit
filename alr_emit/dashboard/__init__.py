"""The dashboard's data contract: resolved contribution rows as columnar JSON.

``build_data`` loads OpenALR files with the viewer engine and emits one
document (``DATA_CONTRACT.md``). It resolves nothing itself: every figure
comes from the viewer's own functions.
"""

from alr_emit.dashboard.builder import DATA_VERSION, build_data

__all__ = ["DATA_VERSION", "build_data"]
