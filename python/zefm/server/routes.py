"""Explicit, deliberately small local file-manager route registry."""
GET_ROUTES = frozenset({
    "/", "/browse", "/calendar", "/calendar-week", "/calendar-export", "/calendar-export-one", "/calendar-import", "/calendar-import.js", "/diary", "/diary-search", "/diary-agenda", "/diary-edit", "/diary-delete", "/new-file", "/new-database", "/database", "/view", "/edit", "/raw", "/notes", "/note-edit",
    "/rtl-keymap.js", "/dictionary", "/dictionary-lookup", "/copy", "/rename", "/move", "/delete", "/trash", "/extract-entry", "/view-entry", "/listing", "/listing.css", "/listing.js", "/math.css", "/mathjax-config.js",
    "/api/files", "/api/listing-page", "/search-text", "/pdf", "/djvu-page", "/site/", "/build", "/build.js",
})
POST_ROUTES = frozenset({
    "/calendar-import-preview", "/calendar-import", "/edit", "/diary", "/diary-preview", "/diary-edit", "/diary-delete", "/note-edit", "/new-file", "/new-database", "/database", "/open-editor", "/mkdir", "/copy", "/rename", "/move", "/delete", "/restore", "/extract-entry", "/build",
})


def permitted(method: str, path: str) -> bool:
    return (method == "GET" and path.startswith("/site/")) or path in (GET_ROUTES if method == "GET" else POST_ROUTES if method == "POST" else ())
