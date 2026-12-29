"""Atomic counters in the shared cache, for limits that parallel requests must not slip past."""

from django.core.cache import cache


def count_hit(key, window_seconds, amount=1):
    """Count one event (or ``amount``) under ``key`` and return the total; the window starts at the first."""
    if cache.add(key, amount, window_seconds):
        return amount
    try:
        return cache.incr(key, amount)
    except ValueError:  # Expired between add and incr, so this event starts over.
        return amount
