from django.apps import AppConfig


class AppConfig(AppConfig):
    name = "app"

    def ready(self):
        from app.services import audit_log, ticket_files

        audit_log.connect_signals()
        ticket_files.connect_signals()
