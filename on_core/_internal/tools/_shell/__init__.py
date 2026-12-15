"""Shell execution machinery owned by the shell tool.

Not model-facing: ``executor.py`` owns process lifecycle and ``environment.py``
captures the login-shell environment. Only the tool layer imports this package;
``SessionRuntime`` reaches shell execution through ``ToolManager``.
"""
