import re

from django.db import migrations, models
from django.db.models import Q

UMLAUTS = str.maketrans({"Ä": "AE", "Ö": "OE", "Ü": "UE", "ß": "SS"})


def _key_base(name):
    # Same rule as app.models.suggest_project_key, frozen here for the migration.
    letters = re.sub(r"[^A-Z0-9]", "", (name or "").upper().translate(UMLAUTS))
    letters = letters.lstrip("0123456789")
    return (letters or "P")[:6].ljust(2, "X")


def number_projects(apps, schema_editor):
    """Lists become projects: each gets a key from its name, its tasks get numbers by age."""
    TaskList = apps.get_model("app", "TaskList")
    Task = apps.get_model("app", "Task")
    taken = set()
    for project in TaskList.objects.order_by("id"):
        base = _key_base(project.name)
        key, suffix = base, 2
        while key in taken:
            key = f"{base[: 10 - len(str(suffix))]}{suffix}"
            suffix += 1
        taken.add(key)
        number = 0
        # Subtasks belong to their parent's project.
        Task.objects.filter(parent__task_list=project).exclude(task_list=project).update(task_list=project)
        for task in Task.objects.filter(task_list=project).order_by("created_at", "id"):
            number += 1
            task.number = number
            task.save(update_fields=["number"])
        project.key = key
        project.next_number = number + 1
        project.save(update_fields=["key", "next_number"])
    Task.objects.filter(is_done=True).update(stage="done")
    Task.objects.filter(is_done=False, is_in_progress=True).update(stage="in_progress")


class Migration(migrations.Migration):
    dependencies = [
        ("app", "0136_system_settings_disabled_tools"),
    ]

    operations = [
        migrations.AddField(
            model_name="task",
            name="epic",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=models.deletion.SET_NULL,
                related_name="epic_items",
                to="app.task",
            ),
        ),
        migrations.AddField(
            model_name="task",
            name="kind",
            field=models.CharField(
                choices=[("epic", "Epic"), ("story", "Story"), ("task", "Aufgabe"), ("bug", "Bug")],
                default="task",
                max_length=10,
            ),
        ),
        migrations.AddField(
            model_name="task",
            name="number",
            field=models.PositiveIntegerField(blank=True, editable=False, null=True),
        ),
        migrations.AddField(
            model_name="task",
            name="stage",
            field=models.CharField(default="open", max_length=12),
        ),
        migrations.AddField(
            model_name="tasklist",
            name="key",
            field=models.CharField(max_length=10, null=True),
        ),
        migrations.AddField(
            model_name="tasklist",
            name="next_number",
            field=models.PositiveIntegerField(default=1),
        ),
        migrations.RunPython(number_projects, migrations.RunPython.noop),
        migrations.AlterField(
            model_name="tasklist",
            name="key",
            field=models.CharField(max_length=10, unique=True),
        ),
        migrations.AddConstraint(
            model_name="task",
            constraint=models.UniqueConstraint(
                condition=Q(number__isnull=False),
                fields=("task_list", "number"),
                name="unique_ticket_number_per_project",
            ),
        ),
    ]
