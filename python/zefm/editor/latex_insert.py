"""Source-level LaTeX environment and definition templates."""
import re

ENVIRONMENTS = (
    "equation", "equation*", "align", "align*", "gather", "gather*",
    "multline", "multline*", "split", "cases", "matrix", "pmatrix",
    "bmatrix", "itemize", "enumerate", "description", "theorem",
    "lemma", "proposition", "corollary", "definition", "proof",
    "remark", "quote", "center", "figure", "table", "tabular",
)

_NAME = re.compile(r"[A-Za-z][A-Za-z0-9@:_-]*\*?\Z")
_MACRO = re.compile(r"[A-Za-z]+\Z")


def latex_environment(name, selected="", argument=""):
    """Wrap selection verbatim, or insert a skeleton and return caret offset.

    argument is raw LaTeX, e.g. {cc} for tabular or [htbp] for figure.
    """
    if not _NAME.fullmatch(name):
        raise ValueError("Invalid environment name")
    opening = r"\begin{" + name + "}" + argument + "\n"
    closing = "\n" + r"\end{" + name + "}"
    if selected:
        return opening + selected + closing, len(opening)
    body = r"\item " if name in ("itemize", "enumerate", "description") else ""
    return opening + body + closing, len(opening + body)


def latex_definition(kind, name, nargs=0, selected="", title=""):
    """Construct a definition at the insertion point; never move it automatically."""
    if type(nargs) is not int or not 0 <= nargs <= 9:
        raise ValueError("Number of arguments must be 0–9")
    count = "[" + str(nargs) + "]" if nargs else ""
    if kind in ("newcommand", "renewcommand", "providecommand"):
        name = name.removeprefix("\\")
        if not _MACRO.fullmatch(name):
            raise ValueError("Use a macro name consisting of letters")
        prefix = "\\" + kind + "{\\" + name + "}" + count + "{"
        return prefix + selected + "}", len(prefix)
    if kind == "newenvironment":
        if not _NAME.fullmatch(name):
            raise ValueError("Invalid environment name")
        prefix = r"\newenvironment{" + name + "}" + count + "{"
        return prefix + selected + "}{}", len(prefix)
    if kind == "newtheorem":
        if not _NAME.fullmatch(name):
            raise ValueError("Invalid theorem environment name")
        if not title.strip():
            raise ValueError("Theorem display title must not be empty")
        value = r"\newtheorem{" + name + "}{" + title + "}"
        return value, len(value)
    raise ValueError("Unknown LaTeX definition")
