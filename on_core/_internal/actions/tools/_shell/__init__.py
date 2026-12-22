"""Shell execution machinery owned by the shell tool.

Not model-facing: ``executor.py`` owns process lifecycle; the login-shell
environment snapshot lives in ``_internal/primitives/shell_env.py``. The shell
tool runs the command itself through the local executor and formats the
result with its pure formatter; the session binds workspace and
spill-directory context into the tool function. The session warms the cached
login-shell environment at open.
"""
