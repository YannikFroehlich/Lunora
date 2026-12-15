"""Template side of app.services.ticket_icons (LUNORA-82)."""

from django import template
from django.utils.html import format_html_join

from app.services import ticket_icons

register = template.Library()


@register.simple_tag
def icon_option(icon_kind, value):
    """The icon attributes of an <option> in a data-icon-select dropdown: {% icon_option "kind" value %}."""
    attrs = ticket_icons.option_icon_attrs(icon_kind, value)
    return format_html_join(" ", '{}="{}"', attrs.items())


@register.filter
def kind_icon(kind):
    return ticket_icons.kind_icon(kind)


@register.filter
def priority_icon(priority):
    return ticket_icons.priority_icon(priority)
