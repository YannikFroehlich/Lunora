from django.apps import AppConfig


class AppConfig(AppConfig):
    name = "app"

    def ready(self):
        from app.services import audit_log, shopping_lists, ticket_files

        audit_log.connect_signals()
        shopping_lists.connect_signals()
        ticket_files.connect_signals()
