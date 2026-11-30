"""alr_harness_test: drives a real coding-agent terminal UI inside a private
terminal multiplexer and checks what alr wrote, from files.

It is a development tool. It is not part of the alr-emit wheel and the default
test run does not collect it. Its own offline tests live in ``tests/`` next to
this package and run with an explicit path.
"""

__all__ = ["alr_assert", "cli", "harness", "results", "runner", "sandbox", "scenario", "scenarios", "terminal"]
