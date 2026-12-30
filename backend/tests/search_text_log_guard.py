"""Static check that log calls do not name the search text (EXAMCRAFT-74)."""

import ast

_SEARCH_TEXT_NAMES = {"topic", "query", "user_message"}


def logged_search_text(source: str) -> list[int]:
    """Lines whose log call, span tag or NoContextError names the search text.

    Its length is fine: ``len(...)`` is skipped.
    """

    def leaks(node: ast.AST) -> bool:
        if isinstance(node, ast.Call) and getattr(node.func, "id", None) == "len":
            return False
        if getattr(node, "attr", getattr(node, "id", None)) in _SEARCH_TEXT_NAMES:
            return True
        return any(leaks(child) for child in ast.iter_child_nodes(node))

    def is_sink(func: ast.expr) -> bool:
        owner = getattr(getattr(func, "value", None), "id", None)
        return owner == "logger" or getattr(func, "id", None) in {
            "set_span_tag",
            "NoContextError",
        }

    return [
        node.lineno
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.Call)
        and is_sink(node.func)
        and any(leaks(arg) for arg in [*node.args, *node.keywords])
    ]
