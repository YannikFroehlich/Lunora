import hashlib
import json
from functools import lru_cache
from pathlib import Path

from django import template
from django.conf import settings
from django.contrib.staticfiles import finders
from django.templatetags.static import static

register = template.Library()

# Part of every digest. Bump it to give all versioned URLs new values, e.g. when a CDN
# cached a stale file under a current URL (2: digests moved to the served file).
DIGEST_SALT = b"2"


@lru_cache(maxsize=256)
def _content_digest(file_path, modified_ns, size):
    """Return a cached digest that is invalidated when the file changes."""
    del modified_ns, size
    digest = hashlib.sha256(DIGEST_SALT)
    with Path(file_path).open("rb") as static_file:
        for chunk in iter(lambda: static_file.read(64 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()[:12]


def _served_file(path):
    """The file the browser actually gets for `path`.

    In production nginx serves the collected copy in STATIC_ROOT. Hashing the source file
    instead let pages announce a new version as soon as a deploy had pulled the code, while
    nginx still served the old collected file until collectstatic ran, and Cloudflare cached
    that old file under the new URL. With DEBUG the dev server serves the source file.
    """
    if not settings.DEBUG and settings.STATIC_ROOT:
        collected = Path(settings.STATIC_ROOT) / path
        if collected.is_file():
            return collected
    resolved_path = finders.find(path)
    if isinstance(resolved_path, (list, tuple)):
        resolved_path = resolved_path[0] if resolved_path else None
    return Path(resolved_path) if resolved_path else None


def _static_digest(path):
    file_path = _served_file(path)
    if file_path is None:
        return ""
    file_stat = file_path.stat()
    return _content_digest(
        str(file_path),
        file_stat.st_mtime_ns,
        file_stat.st_size,
    )


@lru_cache(maxsize=4)
def _load_dist_manifest(manifest_path, modified_ns, size):
    del modified_ns, size
    try:
        data = json.loads(Path(manifest_path).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _effective_path(path):
    """Serve the prebuilt minified asset in production (LUNORA-124), raw source in DEBUG."""
    use_minified = getattr(settings, "USE_MINIFIED_STATIC", not settings.DEBUG)
    if not use_minified:
        return path
    manifest_file = _served_file("dist/manifest.json")
    if manifest_file is None:
        return path
    stat = manifest_file.stat()
    manifest = _load_dist_manifest(str(manifest_file), stat.st_mtime_ns, stat.st_size)
    minified = manifest.get(path)
    if minified and _served_file(minified) is not None:
        return minified
    return path


@register.simple_tag
def versioned_static(path):
    """Build a static URL with a version derived from the file contents."""
    effective = _effective_path(path)
    url = static(effective)
    digest = _static_digest(effective)
    if not digest:
        return url

    separator = "&" if "?" in url else "?"
    return f"{url}{separator}v={digest}"


@register.simple_tag
def static_version(*paths):
    """Build one stable version from several static files."""
    digest = hashlib.sha256()
    for path in paths:
        effective = _effective_path(path)
        digest.update(effective.encode("utf-8"))
        digest.update(_static_digest(effective).encode("ascii"))
    return digest.hexdigest()[:12]


def app_icon_url(name):
    """URL of an app icon (favicon, touch or manifest icon) for this instance: the dev instance's
    carry a "DEV" badge (LUNORA_ICON_DIR, built by scripts/make-dev-icons.py)."""
    return static(f"{settings.LUNORA_ICON_DIR}/{name}")


@register.simple_tag
def app_icon(name):
    return app_icon_url(name)
