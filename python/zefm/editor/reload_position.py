"""Map cursor and viewport indices between old and reloaded text.

Use common unchanged edges and bounded line comparison. Large changed
regions use exact unique-line anchors or a clamped approximate position.
"""
from difflib import SequenceMatcher


def reload_positions(old, new, indices):
    """Map Tk line.column indices, clamping columns and removed lines."""
    before, after = old.split("\n"), new.split("\n")
    n, m = len(before), len(after)
    prefix = 0
    while prefix < min(n, m) and before[prefix] == after[prefix]:
        prefix += 1
    suffix = 0
    while (suffix < min(n, m) - prefix and
           before[n-1-suffix] == after[m-1-suffix]):
        suffix += 1
    a, b = before[prefix:n-suffix], after[prefix:m-suffix]
    # Avoid expensive diffs on very large or highly repetitive documents.
    ops = (SequenceMatcher(None, a, b).get_opcodes()
           if max(len(a), len(b)) <= 2000 else [])

    def map_line(line):
        if line < prefix:
            return line
        if line >= n-suffix:
            return line + m-n
        relative = line-prefix
        for tag, i, j, k, l in ops:
            if i <= relative < j:
                if tag == "equal":
                    return prefix + k + relative-i
                if tag == "replace":
                    return prefix + k + min(relative-i, max(0, l-k-1))
                return prefix + k
        if before[line].strip() and b.count(before[line]) == 1:
            return prefix + b.index(before[line])
        return prefix + min(relative, max(0, len(b)-1))

    result = []
    for index in indices:
        line, column = map(int, index.split("."))
        line = max(0, min(n-1, line-1))
        target = max(0, min(m-1, map_line(line)))
        result.append(f"{target+1}.{max(0, min(column, len(after[target])))}")
    return tuple(result)
