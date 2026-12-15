"""GitHub integration for ticket projects (LUNORA-102).

A project owner links one GitHub repository (``ProjectRepository``) and adds a webhook there that
posts to ``/integrations/github/<webhook_id>/`` with the shown secret. Every delivery is checked
against that secret (HMAC-SHA256, ``X-Hub-Signature-256``) before its payload is read. Commits,
branches and pull requests whose message, name, title or description carry one of the project's
ticket keys (``LUNORA-12``, any case) become ``TicketDevItem`` rows on those tickets. With
``auto_status`` on, a merge into ``test_branch`` moves the named tickets to In Test and one into
``release_branch`` to Erledigt, never backwards; those changes land in the history as GitHub's.

The secret is a credential: it is shown only to the project owner and never logged or exported.
"""

import hashlib
import hmac
import re
import secrets
from datetime import UTC, datetime
from urllib.parse import quote

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from app.models import ProjectRepository, Task, TaskList, TicketDevItem, TicketEvent
from app.services.tasks import _apply_task_status, visible_tasks

REPOSITORY_PATTERN = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})/[A-Za-z0-9_.-]{1,100}$")
BRANCH_PATTERN = re.compile(r"^[A-Za-z0-9._/-]{1,100}$")
GITHUB_URL_PREFIX = "https://github.com/"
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


def save_repository(user, project_id, *, full_name, auto_status=False, test_branch="", release_branch=""):
    """Link (or change) the GitHub repository of one of the user's own projects."""
    project = TaskList.objects.get(owner=user, pk=project_id)
    name = (full_name or "").strip().removeprefix(GITHUB_URL_PREFIX).removesuffix(".git").strip("/")
    if not REPOSITORY_PATTERN.match(name):
        raise ValidationError("Bitte das Repository als „besitzer/name“ angeben.")
    test = _clean_branch(test_branch, "Test-Branch")
    release = _clean_branch(release_branch, "Release-Branch")
    if test and test == release:
        raise ValidationError("Test- und Release-Branch müssen verschieden sein.")
    repository, created = ProjectRepository.objects.get_or_create(
        project=project, defaults={"full_name": name, "webhook_secret": new_secret()}
    )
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


def remove_repository(user, project_id):
    """Unlink the repository. The commits and pull requests already on tickets stay there."""
    return ProjectRepository.objects.filter(project__owner=user, project_id=project_id).delete()[0] > 0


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
    """Move each ticket forward to ``stage`` (never back), noted as GitHub's in the history."""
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
        moved.append(task)
    return moved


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


def _handle_pull_request(repository, payload):
    pull = payload.get("pull_request")
    if not isinstance(pull, dict) or not pull.get("number"):
        return {"linked": 0, "moved": 0}
    head = _text((pull.get("head") or {}).get("ref"), 200)
    base = _text((pull.get("base") or {}).get("ref"), 200)
    if pull.get("merged"):
        state = TicketDevItem.STATE_MERGED
    elif pull.get("state") == "closed":
        state = TicketDevItem.STATE_CLOSED
    elif pull.get("draft"):
        state = TicketDevItem.STATE_DRAFT
    else:
        state = TicketDevItem.STATE_OPEN
    url = _github_url(pull.get("html_url"))
    if not url:
        return {"linked": 0, "moved": 0}
    numbers = ticket_numbers(
        repository.project.key, pull.get("title"), str(pull.get("body") or "")[:20000], head
    )
    tasks = _tickets(repository, numbers)
    linked = 0
    for task in tasks:
        _, created = TicketDevItem.objects.update_or_create(
            task=task,
            kind=TicketDevItem.KIND_PULL,
            ref=str(pull["number"])[:20],
            defaults={
                "title": _text(pull.get("title"), 300),
                "url": url,
                "state": state,
                "branch": head,
                "base_branch": base,
                "author": _text((pull.get("user") or {}).get("login"), 100),
                "occurred_at": _when(
                    pull.get("merged_at") or pull.get("updated_at") or pull.get("created_at")
                ),
            },
        )
        linked += int(created)
    moved = 0
    if payload.get("action") == "closed" and state == TicketDevItem.STATE_MERGED:
        stage = _target_stage(repository, base)
        if stage:
            moved = len(advance_tickets(tasks, stage))
    return {"linked": linked, "moved": moved}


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
                result = {"status": "ok", **HANDLERS[event](repository, payload)}
    repository.last_delivery_at = timezone.now()
    repository.last_event = _text(event, 40)
    repository.save(update_fields=["last_delivery_at", "last_event"])
    return result


def dev_items_context(task):
    """The ticket page's "Entwicklung" block: pull requests, branches and the latest commits."""
    items = list(task.dev_items.all())
    pulls = [item for item in items if item.kind == TicketDevItem.KIND_PULL]
    branches = [item for item in items if item.kind == TicketDevItem.KIND_BRANCH]
    commits = [item for item in items if item.kind == TicketDevItem.KIND_COMMIT]
    return {
        "pulls": pulls,
        "branches": branches,
        "commits": commits,
        "commit_count": len(commits),
        "any": bool(items),
    }
