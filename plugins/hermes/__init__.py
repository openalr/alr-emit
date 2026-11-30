"""Hermes gateway plugin shim wiring alr-emit's observer into the hook surface.

``alr install hermes --yes`` installs it (copied, pinned, admitted by
Hermes's own package manager, gateway restarted, load proved); the gateway
then emits one alr/0.1 record per completed turn into the configured sink.

``pre_llm_call`` fixes each turn's index at its start and journals the
tags in force; ``/alr-tag``, ``/alr-ctl``,
``/alr-turns``, ``/alr-grade``, ``/alr-help`` and ``/alr`` are native plugin
commands answered inline, with no model
call and no turn (interactive only: one-shot ``hermes -q`` sends a command
to the model).
"""

import atexit

from alr_emit.adapters.hermes import AlrEmitObserver
from alr_emit.commands import NAMES

OBSERVER = AlrEmitObserver()

HOOKS = (
    ("pre_llm_call", OBSERVER.start_turn),
    ("post_api_request", OBSERVER.capture_api_usage),
    ("post_auxiliary_call", OBSERVER.capture_auxiliary_usage),
    ("post_tool_call", OBSERVER.capture_tool_call),
    ("post_llm_call", OBSERVER.flush_turn),
    ("subagent_start", OBSERVER.link_subagent),
    ("subagent_stop", OBSERVER.close_subagent),
    ("on_session_finalize", OBSERVER.finalize_session),
)

COMMANDS = NAMES  # the installer's table of commands, through the command core


def _argument_text(args, kwargs):
    """The command's argument text, from whichever form the host passes."""
    for key in ("args", "raw_args", "arguments", "argument", "text"):
        value = kwargs.get(key)
        if isinstance(value, str):
            return value
        if isinstance(value, (list, tuple)):
            return " ".join(str(v) for v in value)
    for value in args:
        if isinstance(value, str):
            return value
        if isinstance(value, (list, tuple)):
            return " ".join(str(v) for v in value)
    return ""


def command_handler(name):
    """The handler ``register_command`` gets for one command: returns the answer."""

    def handler(*args, **kwargs):
        return OBSERVER.run_command(name, _argument_text(args, kwargs),
                                    session_id=kwargs.get("session_id"))

    handler.__name__ = name.replace("-", "_")
    return handler


def register(ctx):
    """Register the turn-start, usage, tool, flush, subagent and finalize hooks
    and the alr commands."""
    for hook, callback in HOOKS:
        ctx.register_hook(hook, callback)
    register_command = getattr(ctx, "register_command", None)
    if callable(register_command):
        for name in COMMANDS:
            register_command(name, command_handler(name))
    # The project config is the SESSION's, not the gateway process's: Hermes
    # offers the session's working directory as ``ctx.session_cwd()``.
    session_cwd = getattr(ctx, "session_cwd", None)
    if callable(session_cwd):
        OBSERVER.cwd_provider = session_cwd
    atexit.register(OBSERVER.flush_all)
