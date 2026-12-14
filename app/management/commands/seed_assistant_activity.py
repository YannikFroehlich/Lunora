"""Demo entries for Settings → Sicherheit → KI-Assistenten, to see the panel on a test instance.

Creates two demo clients (one disconnected) and a handful of logged changes for one account, all
marked by client ids starting with `demo-` and the documentation address 192.0.2.10, so `--clear`
removes exactly them. Refuses to run unless e-mail goes to the console, like scripts/refresh-dev.sh:
that is what tells the dev instance (and a local setup) from production.
"""

from datetime import timedelta

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from app.models import AssistantClient, AuditLogEntry
from app.services.assistant_access import TOOL_TITLES
from app.services.assistant_clients import OUTCOME_FAILED, OUTCOME_OK, OUTCOME_REFUSED, call_summary

DEMO_PREFIX = "demo-"
DEMO_IP = "192.0.2.10"  # RFC 5737 documentation address, never a real client
CONSOLE_BACKEND = "django.core.mail.backends.console.EmailBackend"

# (minutes ago, client, tool, arguments, outcome)
DEMO_CALLS = [
    (2, "demo-claude", "task_set_status", {"key": "LUNORA-12"}, OUTCOME_OK),
    (5, "demo-claude", "ticket_comment", {"key": "LUNORA-12"}, OUTCOME_OK),
    (9, "demo-claude", "ticket_sprint", {"keys": ["LUNORA-12", "LUNORA-13"]}, OUTCOME_OK),
    (40, "demo-claude", "shopping_list_add", {}, OUTCOME_OK),
    (65, "demo-claude", "wish_list_create", {}, OUTCOME_REFUSED),
    (90, "demo-claude", "task_delete", {"key": "LUNORA-99"}, OUTCOME_FAILED),
    (60 * 26, "demo-gemini", "shopping_list_check", {}, OUTCOME_OK),
]


class Command(BaseCommand):
    help = "Legt Beispiel-Einträge für „KI-Assistenten“ in den Einstellungen an (nur Test-Instanzen)."

    def add_arguments(self, parser):
        parser.add_argument("account", help="Benutzername oder E-Mail-Adresse des Kontos")
        parser.add_argument("--clear", action="store_true", help="Nur die Beispiel-Einträge wieder entfernen")

    def handle(self, *args, account, clear, **options):
        if settings.MAILERS.get("default", {}).get("BACKEND") != CONSOLE_BACKEND:
            raise CommandError("Nur auf Test-Instanzen: DJANGO_EMAIL_BACKEND muss das Console-Backend sein.")
        users = list(
            get_user_model().objects.filter(Q(username__iexact=account) | Q(email__iexact=account))[:2]
        )
        if len(users) != 1:
            raise CommandError(f"Kein eindeutiges Konto für „{account}“ gefunden.")
        user = users[0]
        with transaction.atomic():
            removed = self._clear(user)
            if clear:
                self.stdout.write(self.style.SUCCESS(f"{removed} Beispiel-Einträge entfernt."))
                return
            self._seed(user)
        self.stdout.write(
            self.style.SUCCESS(
                f"2 Beispiel-Assistenten und {len(DEMO_CALLS)} Änderungen für {user.get_username()} angelegt. "
                "Entfernen mit --clear."
            )
        )

    def _clear(self, user):
        clients, _ = AssistantClient.objects.filter(user=user, client_id__startswith=DEMO_PREFIX).delete()
        entries, _ = AuditLogEntry.objects.filter(
            actor=user,
            ip_address=DEMO_IP,
            action__in=[
                AuditLogEntry.ACTION_ASSISTANT_CALL,
                AuditLogEntry.ACTION_ASSISTANT_REVOKED,
                AuditLogEntry.ACTION_ASSISTANT_ALLOWED,
            ],
        ).delete()
        return clients + entries

    def _seed(self, user):
        now = timezone.now()
        claude = AssistantClient.objects.create(user=user, client_id="demo-claude", last_used_at=now)
        gemini = AssistantClient.objects.create(
            user=user, client_id="demo-gemini", last_used_at=now - timedelta(days=1), revoked_at=now
        )
        AssistantClient.objects.filter(pk=claude.pk).update(first_used_at=now - timedelta(days=12))
        AssistantClient.objects.filter(pk=gemini.pk).update(first_used_at=now - timedelta(days=30))
        for minutes, client_id, tool, arguments, outcome in DEMO_CALLS:
            entry = AuditLogEntry.objects.create(
                actor=user,
                actor_label=(user.email or user.get_username())[:254],
                action=AuditLogEntry.ACTION_ASSISTANT_CALL,
                summary=call_summary(client_id, TOOL_TITLES[tool], arguments, outcome),
                ip_address=DEMO_IP,
            )
            AuditLogEntry.objects.filter(pk=entry.pk).update(created_at=now - timedelta(minutes=minutes))
        AuditLogEntry.objects.create(
            actor=user,
            actor_label=(user.email or user.get_username())[:254],
            action=AuditLogEntry.ACTION_ASSISTANT_REVOKED,
            summary="Gemini (demo-gemini)",
            ip_address=DEMO_IP,
        )
