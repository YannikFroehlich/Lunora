"""What each user lets AI assistants do through the MCP endpoint, per area of Lunora.

Stored on `Profile.assistant_permissions` as {area: level}. An area missing there has its default:
`write` for the shopping list (the first area, so nothing changed for those who used it before),
`none` for every area added later, so a new area is never opened without the user asking for it.
The tools in assistant_access.py name the area and the level they need.
"""

NONE = "none"
READ = "read"
WRITE = "write"
LEVELS = [
    (NONE, "Kein Zugriff"),
    (READ, "Nur lesen"),
    (WRITE, "Lesen und ändern"),
]
_RANK = {NONE: 0, READ: 1, WRITE: 2}

# area: label, feature flag the area hangs on (None: always on), default level.
AREAS = {
    "shopping": {"label": "Einkaufszettel", "feature": "tools", "default": WRITE},
    "wishlist": {"label": "Wunschlisten", "feature": "tools", "default": NONE},
    "tasks": {"label": "Aufgaben", "feature": "tasks", "default": NONE},
    # The calendar has no switch of its own; creating and changing events hangs on
    # calendar_event_creation (assistant_access.TOOL_FEATURES).
    "calendar": {"label": "Kalender", "feature": None, "default": NONE},
    "notes": {"label": "Notizen", "feature": "notes", "default": NONE},
}


def area_levels(profile):
    """{area: level} for every known area: the stored choice where valid, else the area's default."""
    stored = profile.assistant_permissions if isinstance(profile.assistant_permissions, dict) else {}
    return {
        area: stored.get(area) if stored.get(area) in _RANK else spec["default"]
        for area, spec in AREAS.items()
    }


def allows(levels, area, needed):
    return _RANK[levels.get(area, NONE)] >= _RANK[needed]


def set_area_levels(profile, levels):
    """Store the given levels (known areas and levels only) and keep nothing else."""
    profile.assistant_permissions = {
        area: level for area, level in levels.items() if area in AREAS and level in _RANK
    }
    profile.save(update_fields=["assistant_permissions"])
