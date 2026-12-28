"""Phone tab bar per area: pages that belong together get tabs of their own instead of the main areas."""

from typing import NamedTuple


class AreaTab(NamedTuple):
    label: str
    icon: str
    url_name: str
    # Key in feature_flags(); None = always there.
    flag: str | None = None
    # Pages below this one, which show its tab as the current one.
    subpages: tuple[str, ...] = ()


# Next to these stands "Lunora", which opens every area, so four tabs are the most that fit. Pages in
# none of the groups keep the bar with the main areas; the ticket area has its own (tickets/sidebar.html).
AREA_BARS = (
    (
        "Kalender",
        (
            AreaTab("Kalender", "fa-regular fa-calendar", "calendar", None, ("calendar_event_detail",)),
            AreaTab("Woche", "fa-solid fa-calendar-week", "week"),
            AreaTab("Urlaub", "fa-solid fa-umbrella-beach", "vacation_planner", "vacation_planner"),
            AreaTab("Kontakte", "fa-solid fa-address-book", "contacts", "tool_contacts"),
        ),
    ),
    (
        "Einkaufen und Kochen",
        (
            AreaTab(
                "Einkauf", "fa-solid fa-basket-shopping", "shopping_list", "tool_shopping", ("shopping_scan",)
            ),
            AreaTab("Rezepte", "fa-solid fa-utensils", "recipes", "tool_recipes", ("recipe_detail",)),
            AreaTab("Wünsche", "fa-solid fa-gift", "wish_lists", "tool_wishlist", ("wish_list_detail",)),
        ),
    ),
    (
        "Finanzen",
        (
            AreaTab(
                "Ausgaben",
                "fa-solid fa-scale-balanced",
                "expense_groups",
                "tool_expenses",
                ("expense_group_detail",),
            ),
            AreaTab("Verträge", "fa-solid fa-file-signature", "contracts", "tool_contracts"),
            AreaTab("Verliehen", "fa-solid fa-handshake", "loans", "tool_loans"),
        ),
    ),
    (
        "Gewohnheiten und Lernen",
        (
            AreaTab("Gewohnheiten", "fa-solid fa-seedling", "habits", "tool_habits"),
            AreaTab("Fokus", "fa-solid fa-hourglass-half", "focus_timer", "tool_focus"),
            AreaTab(
                "Vokabeln",
                "fa-solid fa-language",
                "vocabulary_lists",
                "tool_vocabulary",
                ("vocabulary_list_detail", "vocabulary_practice"),
            ),
        ),
    ),
    (
        "Team und Zeichnen",
        (
            AreaTab("Retro", "fa-solid fa-clock-rotate-left", "retro_boards", "tool_retro", ("retro_board",)),
            AreaTab("Poker", "fa-solid fa-layer-group", "poker_sessions", "tool_poker", ("poker_session",)),
            AreaTab(
                "Whiteboard",
                "fa-solid fa-pen-ruler",
                "whiteboards",
                "tool_whiteboard",
                ("whiteboard_editor",),
            ),
            AreaTab(
                "UML", "fa-solid fa-diagram-project", "uml_diagrams", "tool_uml", ("uml_diagram_editor",)
            ),
        ),
    ),
)


def area_bar(url_name, flags):
    """The bar for a page as {"label", "tabs"}, or None where the main areas are the better choice."""
    for label, tabs in AREA_BARS:
        if not any(url_name in (tab.url_name, *tab.subpages) for tab in tabs):
            continue
        shown = [
            {
                "label": tab.label,
                "icon": tab.icon,
                "url_name": tab.url_name,
                "is_current": url_name in (tab.url_name, *tab.subpages),
            }
            for tab in tabs
            if tab.flag is None or flags[tab.flag]
        ]
        # A single tab leads nowhere but here.
        return {"label": label, "tabs": shown} if len(shown) > 1 else None
    return None
