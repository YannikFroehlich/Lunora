"""Icons and color marks of ticket choices (LUNORA-82), shared by the icon partials and the
icon dropdowns: an option of a ``data-icon-select`` <select> carries ``data-icon-wrap`` (classes
of the colored mark) and ``data-icon`` (a Font Awesome icon inside it, optional), which base.js
renders in the option list and on the closed control."""

KIND_ICONS = {
    "epic": "fa-bolt",
    "story": "fa-bookmark",
    "task": "fa-check",
    "bug": "fa-bug",
    "subtask": "fa-diagram-project",
}
PRIORITY_ICONS = {
    "high": "fa-angles-up",
    "medium": "fa-equals",
    "low": "fa-angle-down",
    "none": "fa-minus",
}
ICON_KINDS = ("kind", "priority", "status", "tone")


def kind_icon(kind):
    return KIND_ICONS.get(kind, KIND_ICONS["task"])


def priority_icon(priority):
    return PRIORITY_ICONS.get(priority, PRIORITY_ICONS["low"])


def option_icon_attrs(icon_kind, value):
    """The data attributes of one option, or {} for values without a mark (an "Alle …" entry).

    icon_kind is "kind" (ticket type), "priority", "status" (a stage, or several joined by
    commas: the first one's dot) or "tone" (a user-picked color such as a label's)."""
    value = str(value or "")
    if not value:
        return {}
    if icon_kind == "kind":
        return {
            "data-icon-wrap": f"ticket-kind-icon kind-{value}",
            "data-icon": f"fa-solid {kind_icon(value)}",
        }
    if icon_kind == "priority":
        return {
            "data-icon-wrap": f"ticket-priority is-{value}",
            "data-icon": f"fa-solid {priority_icon(value)}",
        }
    if icon_kind == "status":
        return {"data-icon-wrap": f"ticket-status-dot is-{value.split(',')[0]}"}
    if icon_kind == "tone":
        return {"data-icon-wrap": f"icon-select-swatch tone-{value}"}
    return {}
