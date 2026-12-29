"""GitHub integration for ticket projects (LUNORA-102).

A project owner links one GitHub repository (``ProjectRepository``) and adds a webhook there that
posts to ``/integrations/github/<webhook_id>/`` with the shown secret. Every delivery is checked
against that secret (HMAC-SHA256, ``X-Hub-Signature-256``) before its payload is read. Commits,
branches and pull requests whose message, name, title or description carry one of the project's
ticket keys (``LUNORA-12``, any case) become ``TicketDevItem`` rows on those tickets. With
``auto_status`` on, a merge into ``test_branch`` moves the named tickets to In Test and one into
``release_branch`` to Erledigt, never backwards, and puts them into the release of that day
(LUNORA-205); those changes land in the history as GitHub's.

A pull request can also be linked or unlinked by hand (``link_pull_request``, LUNORA-152); its state
then follows the webhook like any other. Title and state of one linked by hand are read once from
GitHub's public API, which answers only for public repositories.

The secret is a credential: it is shown only to the project owner and never logged or exported.
"""

import hashlib
import hmac
import json
import re
import secrets
from datetime import UTC, datetime
from urllib.parse import quote

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Prefetch, Q
from django.utils import timezone

from app.models import ProjectRepository, Release, Task, TaskList, TicketDevItem, TicketEvent
from app.services.safe_fetch import FetchError, fetch, read_capped
from app.services.tasks import _apply_task_status, visible_tasks
from app.services.ticket_watchers import notify_field_changes
from app.services.user_preferences import localtime_for_user

REPOSITORY_PATTERN = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})/[A-Za-z0-9_.-]{1,100}$")
BRANCH_PATTERN = re.compile(r"^[A-Za-z0-9._/-]{1,100}$")
GITHUB_URL_PREFIX = "https://github.com/"
GITHUB_API_PREFIX = "https://api.github.com/"
MAX_API_BYTES = 1024 * 1024
# What "PR verknüpfen" takes: 296, #296, owner/name#296 or the pull request's address.
PULL_PATTERN = re.compile(
    r"^(?:#|(?:https://github\.com/)?(?P<repository>[A-Za-z0-9-]+/[A-Za-z0-9_.-]+)(?:/pull/|#))?"
    r"(?P<number>[1-9]\d{0,8})(?:[/?#].*)?$"
)
# The events the webhook needs ("Let me select individual events" on GitHub).
WEBHOOK_EVENTS = ("push", "pull_request", "create", "delete")
# A push carries at most 20 commits with details; a forced long history is cut here.
MAX_COMMITS = 100
# A ticket named by a pull request description of a release lists many keys; more are ignored.
MAX_TICKETS_PER_ITEM = 50
STAGE_ORDER = [
    Task.STATUS_OPEN,
    Task.STATUS_IN_PROGRESS,
    Task.STATUS_IN_REVIEW,
    Task.STATUS_IN_TEST,
    Task.STATUS_DONE,
]


def new_secret():
    return secrets.token_hex(32)


def _clean_branch(value, label):
    branch = (value or "").strip()
    if branch and (not BRANCH_PATTERN.match(branch) or ".." in branch):
        raise ValidationError(f"{label}: Bitte einen gültigen Branch-Namen angeben.")
    return branch


def clean_repository_name(value):
    """``owner/name`` from what was typed, also from the repository's address."""
    name = (value or "").strip().removeprefix(GITHUB_URL_PREFIX).strip("/").removesuffix(".git")
    if not REPOSITORY_PATTERN.match(name):
        raise ValidationError("Bitte das GitHub-Repository als „besitzer/name“ angeben.")
    return name


def save_repository(user, project_id, *, full_name, auto_status=False, test_branch="", release_branch=""):
    """Link (or change) the GitHub repository of one of the user's own projects."""
    project = TaskList.objects.get(owner=user, pk=project_id)
    name = clean_repository_name(full_name)
    test = _clean_branch(test_branch, "Test-Branch")
    release = _clean_branch(release_branch, "Release-Branch")
    if test and test == release:
        raise ValidationError("Test- und Release-Branch müssen verschieden sein.")
    repository, created = ProjectRepository.objects.get_or_create(
        project=project, defaults={"full_name": name, "webhook_secret": new_secret()}
    )
    if repository.full_name.lower() != name.lower():
        # The new repository has no webhook yet, so the project says so again.
        repository.last_delivery_at = None
        repository.last_event = ""
    repository.full_name = name
    repository.auto_status = bool(auto_status)
    repository.test_branch = test
    repository.release_branch = release
    repository.save()
    return repository, created


def regenerate_secret(user, project_id):
    repository = ProjectRepository.objects.get(project__owner=user, project_id=project_id)
    repository.webhook_secret = new_secret()
    repository.save(update_fields=["webhook_secret"])
    return repository


def signature_valid(secret, body, header):
    """Whether ``header`` (``sha256=<hex>``) is the HMAC-SHA256 of ``body`` under ``secret``."""
    if not secret or not header or not header.startswith("sha256="):
        return False
    expected = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, header.removeprefix("sha256="))


def ticket_numbers(project_key, *texts):
    """The ticket numbers of this project named in the texts: ``LUNORA-12``, also ``lunora-12-fix``."""
    pattern = re.compile(
        rf"(?<![A-Za-z0-9]){re.escape(project_key)}-(\d{{1,9}})(?![A-Za-z0-9])", re.IGNORECASE
    )
    numbers = []
    for text in texts:
        for match in pattern.finditer(text or ""):
            number = int(match.group(1))
            if number not in numbers:
                numbers.append(number)
    return numbers[:MAX_TICKETS_PER_ITEM]


def _tickets(repository, numbers):
    if not numbers:
        return []
    project = repository.project
    return list(visible_tasks(project.owner).filter(task_list=project, number__in=numbers))


def _github_url(value):
    url = str(value or "")
    return url if url.startswith(GITHUB_URL_PREFIX) and len(url) <= 500 else ""


def _branch_url(repository, branch):
    return f"{GITHUB_URL_PREFIX}{repository.full_name}/tree/{quote(branch, safe='/')}"


def _when(value):
    try:
        parsed = datetime.fromisoformat(str(value))
    except (TypeError, ValueError):
        return timezone.now()
    return parsed if timezone.is_aware(parsed) else parsed.replace(tzinfo=UTC)


def _text(value, limit):
    return str(value or "")[:limit]


def _target_stage(repository, branch):
    if not repository.auto_status or not branch:
        return None
    if repository.release_branch and branch == repository.release_branch:
        return Task.STATUS_DONE
    if repository.test_branch and branch == repository.test_branch:
        return Task.STATUS_IN_TEST
    return None


def advance_tickets(tasks, stage, *, now=None):
    """Move each ticket forward to ``stage`` (never back), noted as GitHub's in the history. The ones
    that reach Erledigt go into the day's release."""
    moved = []
    labels = dict(Task.STATUS_CHOICES)
    for task in tasks:
        current = task.stage if task.stage in STAGE_ORDER else Task.STATUS_OPEN
        if STAGE_ORDER.index(stage) <= STAGE_ORDER.index(current):
            continue
        _apply_task_status(task, stage, now=now)
        TicketEvent.objects.create(
            task=task,
            via_github=True,
            field="status",
            old_value=labels.get(current, current),
            new_value=labels[stage],
        )
        notify_field_changes(task, None, [("status", labels.get(current, current), labels[stage])])
        moved.append(task)
    if stage == Task.STATUS_DONE:
        _set_daily_release(moved, now or timezone.now())
    return moved


def _set_daily_release(tasks, now):
    """Put finished tickets of one project that have no release yet into the released one named after
    the owner's date ("2026-12-24"), created when it is missing. Subtasks have no release."""
    tasks = [task for task in tasks if task.release_id is None and task.parent_id is None]
    if not tasks:
        return
    project = tasks[0].task_list
    today = localtime_for_user(now, project.owner).date()
    release, _ = Release.objects.get_or_create(
        task_list=project, name=today.isoformat(), defaults={"release_date": today, "released_at": now}
    )
    if release.released_at is None:
        release.released_at = now
        release.save(update_fields=["released_at"])
    for task in tasks:
        task.release = release
        task.save(update_fields=["release", "updated_at"])
        TicketEvent.objects.create(task=task, via_github=True, field="release", new_value=release.name)


def _handle_push(repository, payload):
    ref = str(payload.get("ref") or "")
    if not ref.startswith("refs/heads/"):
        return {"linked": 0, "moved": 0}
    branch = _text(ref.removeprefix("refs/heads/"), 200)
    project = repository.project
    if payload.get("deleted"):
        TicketDevItem.objects.filter(
            task__task_list=project, kind=TicketDevItem.KIND_BRANCH, ref=branch
        ).update(state=TicketDevItem.STATE_DELETED)
        return {"linked": 0, "moved": 0}
    branch_numbers = ticket_numbers(project.key, branch)
    linked = 0
    if payload.get("created") and branch_numbers:
        linked += _link_branch(repository, branch, branch_numbers, payload)
    named_by_commits = []
    for commit in (payload.get("commits") or [])[:MAX_COMMITS]:
        if not isinstance(commit, dict):
            continue
        message = str(commit.get("message") or "")
        sha = _text(commit.get("id"), 40)
        url = _github_url(commit.get("url"))
        commit_numbers = ticket_numbers(project.key, message)
        named_by_commits += [number for number in commit_numbers if number not in named_by_commits]
        if not sha or not url:
            continue
        author = commit.get("author") or {}
        for task in _tickets(
            repository, commit_numbers + [n for n in branch_numbers if n not in commit_numbers]
        ):
            # The first branch a commit came by stays, also once it reaches develop and main.
            _, created = TicketDevItem.objects.get_or_create(
                task=task,
                kind=TicketDevItem.KIND_COMMIT,
                ref=sha,
                defaults={
                    "title": _text(message.splitlines()[0] if message else "", 300),
                    "url": url,
                    "branch": branch,
                    "author": _text(author.get("username") or author.get("name"), 100),
                    "occurred_at": _when(commit.get("timestamp")),
                },
            )
            linked += int(created)
    moved = 0
    stage = _target_stage(repository, branch)
    if stage:
        moved = len(advance_tickets(_tickets(repository, named_by_commits), stage))
    return {"linked": linked, "moved": moved}


def _link_branch(repository, branch, numbers, payload=None):
    sender = (payload or {}).get("sender") or {}
    linked = 0
    for task in _tickets(repository, numbers):
        _, created = TicketDevItem.objects.update_or_create(
            task=task,
            kind=TicketDevItem.KIND_BRANCH,
            ref=branch,
            defaults={
                "title": branch,
                "url": _branch_url(repository, branch),
                "state": TicketDevItem.STATE_OPEN,
                "branch": branch,
                "author": _text(sender.get("login"), 100),
            },
        )
        linked += int(created)
    return linked


def _handle_ref(repository, payload, *, deleted):
    if payload.get("ref_type") != "branch":
        return {"linked": 0, "moved": 0}
    branch = _text(payload.get("ref"), 200)
    if deleted:
        TicketDevItem.objects.filter(
            task__task_list=repository.project, kind=TicketDevItem.KIND_BRANCH, ref=branch
        ).update(state=TicketDevItem.STATE_DELETED)
        return {"linked": 0, "moved": 0}
    numbers = ticket_numbers(repository.project.key, branch)
    return {"linked": _link_branch(repository, branch, numbers, payload), "moved": 0}


def _pull_fields(pull):
    """The TicketDevItem fields of a pull request as GitHub's webhook and API describe it."""
    if pull.get("merged"):
        state = TicketDevItem.STATE_MERGED
    elif pull.get("state") == "closed":
        state = TicketDevItem.STATE_CLOSED
    elif pull.get("draft"):
        state = TicketDevItem.STATE_DRAFT
    else:
        state = TicketDevItem.STATE_OPEN
    return {
        "title": _text(pull.get("title"), 300),
        "url": _github_url(pull.get("html_url")),
        "state": state,
        "branch": _text((pull.get("head") or {}).get("ref"), 200),
        "base_branch": _text((pull.get("base") or {}).get("ref"), 200),
        "author": _text((pull.get("user") or {}).get("login"), 100),
        "occurred_at": _when(pull.get("merged_at") or pull.get("updated_at") or pull.get("created_at")),
    }


def _handle_pull_request(repository, payload):
    pull = payload.get("pull_request")
    if not isinstance(pull, dict) or not pull.get("number"):
        return {"linked": 0, "moved": 0}
    fields = _pull_fields(pull)
    if not fields["url"]:
        return {"linked": 0, "moved": 0}
    project = repository.project
    ref = str(pull["number"])[:20]
    named = _tickets(
        repository,
        ticket_numbers(project.key, pull.get("title"), str(pull.get("body") or "")[:20000], fields["branch"]),
    )
    linked = 0
    for task in named:
        _, created = TicketDevItem.objects.update_or_create(
            task=task, kind=TicketDevItem.KIND_PULL, ref=ref, defaults=fields
        )
        linked += int(created)
    # Every ticket showing this pull request follows it, also one that no longer names it.
    items = TicketDevItem.objects.filter(
        task__task_list=project, kind=TicketDevItem.KIND_PULL, ref=ref, url__iexact=fields["url"]
    )
    items.update(**fields, updated_at=timezone.now())
    moved = 0
    if payload.get("action") == "closed" and fields["state"] == TicketDevItem.STATE_MERGED:
        stage = _target_stage(repository, fields["base_branch"])
        if stage:
            # Linked by hand counts like being named; unlinked by hand doesn't move.
            moving = items.filter(Q(manual=True) | Q(task__in=named), dismissed=False)
            tasks = visible_tasks(project.owner).filter(pk__in=moving.values("task_id"))
            moved = len(advance_tickets(list(tasks), stage))
    return {"linked": linked, "moved": moved}


def _fetch_pull(full_name, number):
    """The pull request from GitHub's public API, or None (private repository, GitHub down)."""
    try:
        body = fetch(
            f"{GITHUB_API_PREFIX}repos/{full_name}/pulls/{number}",
            lambda response: read_capped(response, MAX_API_BYTES, "Die Antwort von GitHub ist zu groß."),
            user_agent="Lunora",
            accept="application/vnd.github+json",
            server="GitHub",
        )
        pull = json.loads(body)
    except (FetchError, ValueError):
        return None
    return pull if isinstance(pull, dict) and pull.get("number") == number else None


def _own_ticket(user, task_id):
    task_id = task_id if str(task_id).isdigit() else 0
    return (
        Task.objects.filter(user=user, pk=task_id, number__isnull=False)
        .select_related("task_list__repository")
        .first()
    )


def _record_pull(task, actor, *, added="", removed=""):
    TicketEvent.objects.create(task=task, actor=actor, field="link", old_value=removed, new_value=added)


def link_pull_request(user, task_id, value):
    """Link a pull request of the project's repository to the user's own ticket by hand."""
    task = _own_ticket(user, task_id)
    if task is None:
        raise ValidationError("Ticket nicht gefunden.")
    repository = getattr(task.task_list, "repository", None)
    if repository is None:
        raise ValidationError("Verknüpfe das Projekt zuerst mit einem GitHub-Repository.")
    match = PULL_PATTERN.match((value or "").strip())
    if not match:
        raise ValidationError("Bitte die Nummer oder den Link des Pull Requests angeben.")
    if match["repository"] and match["repository"].lower() != repository.full_name.lower():
        raise ValidationError(f"Der Pull Request muss aus {repository.full_name} sein.")
    ref = match["number"]
    if task.dev_items.filter(kind=TicketDevItem.KIND_PULL, ref=ref, dismissed=False).exists():
        raise ValidationError(f"PR #{ref} ist schon mit {task.key} verknüpft.")
    pull = _fetch_pull(repository.full_name, int(ref))
    fields = _pull_fields(pull) if pull else {}
    if not fields.get("url"):
        fields["url"] = f"{GITHUB_URL_PREFIX}{repository.full_name}/pull/{ref}"
    with transaction.atomic():
        item, _ = TicketDevItem.objects.update_or_create(
            task=task,
            kind=TicketDevItem.KIND_PULL,
            ref=ref,
            defaults={**fields, "manual": True, "dismissed": False},
        )
        _record_pull(task, user, added=f"PR #{ref}")
    return item


def unlink_pull_request(user, task_id, ref):
    """Take a pull request off the user's own ticket, for good: the webhook doesn't link it again."""
    task = _own_ticket(user, task_id)
    if task is None:
        return False
    with transaction.atomic():
        changed = task.dev_items.filter(
            kind=TicketDevItem.KIND_PULL, ref=str(ref or ""), dismissed=False
        ).update(dismissed=True, manual=False)
        if changed:
            _record_pull(task, user, removed=f"PR #{ref}")
    return bool(changed)


HANDLERS = {
    "push": _handle_push,
    "pull_request": _handle_pull_request,
    "create": lambda repository, payload: _handle_ref(repository, payload, deleted=False),
    "delete": lambda repository, payload: _handle_ref(repository, payload, deleted=True),
}


def handle_delivery(repository, event, payload):
    """Apply one verified webhook delivery. Returns what happened, as plain words and numbers."""
    if event == "ping":
        result = {"status": "pong"}
    elif event not in HANDLERS or not isinstance(payload, dict):
        result = {"status": "ignored"}
    else:
        repo = payload.get("repository") or {}
        if str(repo.get("full_name") or "").lower() != repository.full_name.lower():
            result = {"status": "other_repository"}
        else:
            with transaction.atomic():
                # GitHub reports a merge as push and pull request at the same moment. One after the other,
                # or both find the tickets unmoved and note every change twice.
                ProjectRepository.objects.select_for_update().get(pk=repository.pk)
                result = {"status": "ok", **HANDLERS[event](repository, payload)}
    if result["status"] != "other_repository":
        repository.last_delivery_at = timezone.now()
        repository.last_event = _text(event, 40)
        repository.save(update_fields=["last_delivery_at", "last_event"])
    return result


def sorted_pulls(pulls, repository):
    """The ticket's own pull request first: a release names many tickets and comes after it, one
    closed without a merge last. Otherwise the given order (newest first)."""
    release_branch = repository.release_branch if repository else ""
    return sorted(
        pulls,
        key=lambda item: (
            item.state == TicketDevItem.STATE_CLOSED,
            bool(release_branch) and item.base_branch == release_branch,
        ),
    )


def with_pulls(tickets):
    """Prefetch what ``card_pull`` needs for a whole board."""
    pulls = TicketDevItem.objects.filter(kind=TicketDevItem.KIND_PULL, dismissed=False)
    return tickets.select_related("task_list__repository").prefetch_related(
        Prefetch("dev_items", queryset=pulls, to_attr="pull_items")
    )


def card_pull(ticket):
    """The pull request a board card shows, and how many more there are."""
    pulls = getattr(ticket, "pull_items", None)
    if not pulls:
        return None
    first = sorted_pulls(pulls, getattr(ticket.task_list, "repository", None))[0]
    return {"item": first, "more": len(pulls) - 1}


def dev_items_context(task):
    """The ticket page's pull requests, and its "Entwicklung" block: branches and latest commits."""
    items = [item for item in task.dev_items.all() if not item.dismissed]
    repository = getattr(task.task_list, "repository", None) if task.task_list_id else None
    pulls = sorted_pulls([item for item in items if item.kind == TicketDevItem.KIND_PULL], repository)
    branches = [item for item in items if item.kind == TicketDevItem.KIND_BRANCH]
    commits = [item for item in items if item.kind == TicketDevItem.KIND_COMMIT]
    return {
        "pulls": pulls,
        "branches": branches,
        "commits": commits,
        "commit_count": len(commits),
        "any": bool(branches or commits),
    }
