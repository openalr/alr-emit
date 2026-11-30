"""Imported first by every helper module in ``tests/``: refuses a real home.

An attack driver or a script run outside pytest that imports a helper gets
``home_guard.HomeGuardError`` at that import, before anything is written,
unless ``HOME``, ``ALR_EMIT_HOME`` and ``ALR_EMIT_SINK`` are set and none of
the locations alr-emit would use resolves into the real user's home (see
``home_guard``). It also installs the guard's audit hook in that process.
"""

import home_guard

home_guard.require_scratch_environment()
