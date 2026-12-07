"""The operations of the installer, one function each: the single entry point for every view.

The interactive menu (``flows_*.py``) and the command line (``cli.py``) both build a request,
call a function from this package and present its result. Neither contains any logic of its
own, so a menu action and its command-line twin cannot behave differently.

Modules here must not import the ``ui`` package (tested): when an operation needs a human
decision it asks through :class:`~installer.commands.decisions.Decisions`.
"""
