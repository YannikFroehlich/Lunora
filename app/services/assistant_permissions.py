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

# area: label, feature flag the area hangs on (None: always on) and default level.
AREAS = {
    "shopping": {"label": "Einkaufszettel", "feature": "tool_shopping", "default": WRITE},
    "wishlist": {"label": "Wunschlisten", "feature": "tool_wishlist", "default": NONE},
    "tasks": {"label": "Tickets", "feature": "tasks", "default": NONE},
    # Only the documentation area; the personal notes stay closed.
    "docs": {"label": "Doku", "feature": "docs", "default": NONE},
    # Calendar, notes and weather are deliberately not offered to assistants (LUNORA-27).
}


def area_choices(area):
    """The levels that can be chosen for an area."""
    return list(LEVELS)


def area_levels(profile):
    """{area: level} for every known area: the stored choice where valid, else the area's default."""
    stored = profile.assistant_permissions if isinstance(profile.assistant_permissions, dict) else {}
    levels = {}
    for area, spec in AREAS.items():
        levels[area] = stored.get(area) if stored.get(area) in _RANK else spec["default"]
    return levels


def allows(levels, area, needed):
    return _RANK[levels.get(area, NONE)] >= _RANK[needed]


def set_area_levels(profile, levels):
    """Store the given levels (known areas and levels only) and keep nothing else."""
    profile.assistant_permissions = {
        area: level for area, level in levels.items() if area in AREAS and level in _RANK
    }
    profile.save(update_fields=["assistant_permissions"])
