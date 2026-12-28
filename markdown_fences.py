"""Fence rules shared by the checker and the HTML report."""
import re
from typing import List, Match, Optional, Pattern


FENCE = re.compile(r"^(\s*)(`{3,}|~{3,})(\s*([\w+-]*).*)$")
LIST_ITEM = re.compile(r"^ *(?:[-+*]|[0-9]{1,9}[.)])(?= |$)( *)")


def opening_fence(line: str) -> Optional[Match[str]]:
    match = FENCE.match(line)
    if match and (match[2][0] != "`" or "`" not in match[3]):
        return match
    return None


def closing_fence(marker: str) -> Pattern[str]:
    return re.compile(rf"^\s*{re.escape(marker[0])}{{{len(marker)},}}[ \t]*$")


def list_content_indent(line: str, indents: List[int]) -> int:
    """Update the active list items while scanning lines outside fences."""
    if line.strip():
        expanded = line.expandtabs(4)
        indent = len(expanded) - len(expanded.lstrip(" "))
        while indents and indent < indents[-1]:
            indents.pop()
        parent = indents[-1] if indents else 0
        item = LIST_ITEM.match(expanded)
        if item and indent < parent + 4:
            padding = len(item[1])
            if item.end() < len(expanded) and padding <= 4:
                indents.append(item.end(1))
            else:
                indents.append(item.start(1) + 1)
    return indents[-1] if indents else 0


def leaves_list(line: str, indent: int) -> bool:
    return indent > 0 and not line.expandtabs(4).startswith(" " * indent) and bool(line.strip())
