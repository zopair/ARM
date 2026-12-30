"""dedupe_lines: remove duplicate lines from text.

Generic on purpose: the comparison key, case sensitivity and which copy to keep
are all parameters, so a later task with different inputs can reuse the tool as
it is.
"""

import re


def run(text, params=None):
    params = params or {}
    ignore_case = bool(params.get("ignore_case", False))
    keep = params.get("keep", "first")
    key_pattern = params.get("key_pattern")
    if keep not in ("first", "last"):
        raise ValueError("keep must be 'first' or 'last'")

    lines = text.splitlines()
    trailing_newline = text.endswith("\n")

    def key_of(line):
        value = line
        if key_pattern:
            match = re.search(key_pattern, line)
            if match:
                value = match.group(0)
        return value.casefold() if ignore_case else value

    first_index = {}
    last_index = {}
    for position, line in enumerate(lines):
        key = key_of(line)
        first_index.setdefault(key, position)
        last_index[key] = position

    chosen = first_index if keep == "first" else last_index
    kept_positions = sorted(chosen.values())
    kept_lines = [lines[position] for position in kept_positions]

    output = "\n".join(kept_lines)
    if trailing_newline and kept_lines:
        output += "\n"

    return {
        "output": output,
        "kept": len(kept_lines),
        "removed": len(lines) - len(kept_lines),
    }
