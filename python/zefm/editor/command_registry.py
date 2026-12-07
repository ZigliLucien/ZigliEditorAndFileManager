"""Single registry for menu display and shortcut dispatch.
File/Edit/Run accelerators transcribed from TPEditorX.java.
"""
from dataclasses import dataclass

@dataclass(frozen=True)
class Command:
    label: str
    shortcut: str | None

DICTIONARY_LOOKUP = Command("Look Up Word in Dictionary...", "Shift+Space")

MENUS = {
 "File": [Command(a,b) for a,b in zip(
 ["Open","Save","Save As","Revert Buffer","Print","Quit","Insert File Template"],
 ["F9","F1","F3","Ctrl+F9","Ctrl+P","Ctrl+Q","Ctrl+Shift+T"])],
 "Edit": [Command(a,b) for a,b in zip(
 ["Refresh Buffer","Clear","Redo","Undo","Line Numbers","Find","Replace","Continue Find or Replace","Toggle ClickPad","Copy","Paste","Cut","Go to Matching Delimiter","LaTeX Document Outline","Go to Line","Go to Record","Next Record","Previous Record","Markup Document Outline","Next Markup Heading","Previous Markup Heading"],
 ["F7","F8","F6","F5","Ctrl+F2","Ctrl+S","Ctrl+Shift+R","Ctrl+R","Ctrl+F","Ctrl+C","Ctrl+V","Ctrl+X","Ctrl+Shift+M","Ctrl+Shift+L","Ctrl+G",None,None,None,"Ctrl+Shift+H",None,None])],
 "Run": [Command(a,b) for a,b in zip(
 ["Shell","Compile","Trace","Run Script","Preview Document","Export Document PDF"],
 ["Ctrl+Shift+Z","F4","Ctrl+O","Ctrl+Shift+E","Ctrl+Shift+P",None])]
}

# Presentation grouping is independent of the legacy shortcut configuration.
_DOCUMENT_GROUPS = {
    "Compile": "LaTeX",
    "LaTeX Document Outline": "LaTeX",
    "Trace": "Python",
    "Debug Python": "Python",
    "Run Script": "Python",
    "Go to Record": "JSON",
    "Next Record": "JSON",
    "Previous Record": "JSON",
    "Preview Document": "Markdown",
    "Preview Markdown": "Markdown",
    "Export Document PDF": "Markdown",
    "Export Markdown PDF": "Markdown",
    "Markup Document Outline": "Markdown",
    "Markdown Document Outline": "Markdown",
    "Next Markup Heading": "Markdown",
    "Previous Markup Heading": "Markdown",
    "Next Markdown Heading": "Markdown",
    "Previous Markdown Heading": "Markdown",
}


def grouped_editor_menus(menus):
    """Move document tools without changing command identities or accelerators."""
    groups = {name: [] for name in menus}
    for name in ("Python", "JSON", "Markdown", "LaTeX"):
        groups.setdefault(name, [])
    for original, commands in menus.items():
        for command in commands:
            groups[_DOCUMENT_GROUPS.get(command.label, original)].append(command)
    return groups

class Registry:
    def __init__(self):
        self.commands = {c.label:c for menu in MENUS.values() for c in menu}
        self.keys = {c.shortcut:c.label for c in self.commands.values() if c.shortcut}
        self.handlers = {}
        shortcut_count = sum(bool(c.shortcut) for c in self.commands.values())
        if len(self.keys) != shortcut_count:
            raise ValueError("Duplicate accelerator")
    def bind(self, label, handler):
        if label not in self.commands: raise KeyError(label)
        self.handlers[label] = handler
    def invoke(self, label):
        if label not in self.handlers: raise NotImplementedError(label)
        return self.handlers[label]()
    def key(self, shortcut):
        return self.invoke(self.keys[shortcut])
