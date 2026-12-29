import json
from datetime import date, timedelta
from fractions import Fraction
from urllib.parse import urlsplit

from django.contrib import messages as django_messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.http import FileResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.cache import patch_cache_control
from django.views.decorators.http import require_http_methods, require_POST

from app.forms import ContractForm, HabitForm, HabitReminderForm, RecipeForm, ShoppingItemForm
from app.models import (
    Contract,
    ContractFile,
    Habit,
    MealPlanEntry,
    Recipe,
    ShoppingItem,
    TrashedItem,
    UmlDiagram,
    Whiteboard,
    WhiteboardImage,
)
from app.services.contract_files import CONTRACT_FILE_ACCEPT, add_contract_files
from app.services.contracts import MAX_CONTRACTS, contracts_overview, end_date
from app.services.file_responses import attachment_response
from app.services.habits import habit_items, toggle_habit_check
from app.services.notes import display_name
from app.services.recipe_import import fetch_recipe_for
from app.services.recipes import (
    MAX_RECIPES,
    add_ingredients_to_list,
    add_week_to_list,
    display_ingredients,
    ingredient_rows,
    instruction_steps,
    meal_plan_week,
    plan_recipe,
    recipe_suggestions,
)
from app.services.safe_fetch import FetchError
from app.services.shopping import SUGGESTIONS, classify_item, group_items
from app.services.shopping_lists import (
    end_shopping_list_share,
    list_owner_for,
    list_version,
    share_shopping_list,
    shopping_list_members,
    shopping_list_owners,
)
from app.services.shopping_products import add_shopping_item, attach_products, scan_barcode
from app.services.system_settings import disabled_feature_response, feature_enabled
from app.services.tasks import visible_tasks
from app.services.time_tracking import running_entry, start_timer, stop_timer, week_start_for
from app.services.trash import trash_habit, trash_recipe, trash_tool_item
from app.services.uml_content import validate_uml_document
from app.services.user_preferences import format_user_date, format_user_datetime, localtime_for_user
from app.services.whiteboard_comments import add_comment, comment_threads, delete_comment, set_resolved
from app.services.whiteboard_content import validate_whiteboard_document
from app.services.whiteboard_preview import whiteboard_preview_svg
from app.services.whiteboard_templates import WHITEBOARD_TEMPLATES, whiteboard_template_document
from app.services.whiteboards import (
    WhiteboardConflictError,
    accessible_whiteboards,
    add_whiteboard_image,
    copy_whiteboard_images,
    end_whiteboard_share,
    save_whiteboard,
    share_whiteboard,
    sync_whiteboard,
)
from app.view_models import get_tools_context
from app.views.navigation import local_return_to, posted_id
from app.views.trash_views import trashed_message

# Whiteboard.title has the same length, so _clean_title serves both editors.
UML_TITLE_MAX_LENGTH = UmlDiagram._meta.get_field("title").max_length


def _clean_title(value):
    title = (value or "").strip()
    if not title:
        raise ValidationError("Der Titel darf nicht leer sein.")
    if len(title) > UML_TITLE_MAX_LENGTH:
        raise ValidationError(f"Der Titel darf höchstens {UML_TITLE_MAX_LENGTH} Zeichen lang sein.")
    return title


def _posted_diagram_id(request):
    value = request.POST.get("diagram_id", "")
    return int(value) if value.isdigit() else None


@login_required
def tools(request):
    if not feature_enabled("tools"):
        return disabled_feature_response(request, "tools")
    return render(request, "app/tools.html", get_tools_context(request.user))


@login_required
def habits(request):
    if not feature_enabled("tools"):
        return disabled_feature_response(request, "tools")

    today = localtime_for_user(profile_or_user=request.user).date()
    form_name = request.POST.get("form_name") if request.method == "POST" else None
    habit_form = HabitForm()
    if form_name == "habit_add":
        habit_form = HabitForm(request.POST)
        if habit_form.is_valid():
            habit = habit_form.save(commit=False)
            habit.owner = request.user
            habit.save()
            django_messages.success(request, "Gewohnheit angelegt.")
            return redirect("habits")
    elif form_name == "habit_toggle":
        try:
            day = date.fromisoformat(request.POST.get("date", ""))
        except ValueError:
            day = None
        if day:
            toggle_habit_check(request.user, request.POST.get("habit_id") or 0, day, today)
        return redirect(local_return_to(request) or "habits")
    elif form_name == "habit_reminder":
        habit = Habit.objects.filter(owner=request.user, pk=request.POST.get("habit_id") or 0).first()
        reminder_form = HabitReminderForm(request.POST, instance=habit)
        if habit and reminder_form.is_valid():
            reminder_form.save()
            django_messages.success(
                request,
                "Erinnerung gespeichert." if habit.reminder_time else "Erinnerung ausgeschaltet.",
            )
        return redirect("habits")
    elif form_name == "habit_delete":
        if item := trash_habit(request.user, request.POST.get("habit_id") or 0):
            trashed_message(request, item, "Gewohnheit in den Papierkorb gelegt.")
        return redirect("habits")

    return render(
        request,
        "app/habits.html",
        {"active_page": "tools", "habits": habit_items(request.user, today), "habit_form": habit_form},
    )


def _posted_shopping_item(request, list_owner):
    """The posted item of the open list; a tampered id counts as a missing item."""
    try:
        return ShoppingItem.objects.filter(owner=list_owner, pk=request.POST.get("item_id")).first()
    except ValueError:
        return None


def _shopping_list_url(request, list_owner, query=""):
    """The page of this list, keeping `?list=` on someone else's."""
    params = [] if list_owner == request.user else [f"list={list_owner.pk}"]
    params += [query] if query else []
    return reverse("shopping_list") + ("?" + "&".join(params) if params else "")


@login_required
def shopping_list(request):
    if not feature_enabled("tools"):
        return disabled_feature_response(request, "tools", json_response="version" in request.GET)

    list_owner = list_owner_for(request.user, request.GET.get("list"))
    if list_owner is None:
        # A list that was never or is no longer shared with this user.
        django_messages.info(request, "Dieser Einkaufszettel ist nicht (mehr) mit dir geteilt.")
        return redirect("shopping_list")
    is_own = list_owner == request.user
    page_url = _shopping_list_url(request, list_owner)
    form_name = request.POST.get("form_name") if request.method == "POST" else None
    form = ShoppingItemForm()
    share_error = None
    if form_name == "shopping_add":
        form = ShoppingItemForm(request.POST)
        if form.is_valid():
            # Adding something already on the list (e.g. picked again from the suggestions)
            # brings that row back instead of writing it twice.
            error = add_shopping_item(list_owner, form.cleaned_data["name"], form.cleaned_data["quantity"])
            if error is None:
                # The dashboard widget's add dialog comes back to the dashboard.
                return redirect(local_return_to(request) or _shopping_list_url(request, list_owner, "add=1"))
            form.add_error(None, error)
    elif form_name == "shopping_toggle":
        item = _posted_shopping_item(request, list_owner)
        if item is None:
            return redirect(page_url)
        # The button sends the state it wants, so two people ticking the same item at once both
        # end up with it ticked instead of one toggling it back.
        wanted = request.POST.get("done")
        item.is_done = wanted == "1" if wanted in ("0", "1") else not item.is_done
        item.save(update_fields=["is_done"])
        if return_to := local_return_to(request):
            return redirect(return_to)
        # A ticked item moves to "Im Wagen"; return to the aisle it came from, so a long list
        # doesn't jump around while shopping. An unticked one goes back to its own row.
        anchor = f"group-{classify_item(item.name)[0]}" if item.is_done else f"item-{item.pk}"
        return redirect(f"{page_url}#{anchor}")
    elif form_name == "shopping_delete":
        item = _posted_shopping_item(request, list_owner)
        if item is not None:
            item.delete()
        return redirect(page_url)
    elif form_name == "shopping_clear_done":
        ShoppingItem.objects.filter(owner=list_owner, is_done=True).delete()
        return redirect(page_url)
    elif form_name == "shopping_share" and is_own:
        share_error = share_shopping_list(request.user, request.POST.get("identifier", "")[:254])
        if share_error is None:
            django_messages.success(request, "Der Zettel ist jetzt geteilt.")
            return redirect(page_url)
    elif form_name == "shopping_unshare" and is_own:
        try:
            end_shopping_list_share(request.user.pk, int(request.POST.get("user_id", "")))
        except ValueError:
            pass
        return redirect(page_url)
    elif form_name == "shopping_leave" and not is_own:
        end_shopping_list_share(list_owner.pk, request.user.pk)
        return redirect("shopping_list")

    items = list(ShoppingItem.objects.filter(owner=list_owner))
    version = list_version(items)
    if "version" in request.GET:
        # The page polls this on a shared list to pick up the others' changes.
        return JsonResponse({"version": version}, headers={"Cache-Control": "no-store"})

    # Only after adding: on a phone, focus on opening would cover the list with the keyboard.
    if request.GET.get("add"):
        form.fields["name"].widget.attrs["autofocus"] = True

    members = shopping_list_members(list_owner)
    # Product details come from whoever on the list scanned it, the viewer's own first.
    product_users = list(dict.fromkeys([request.user, list_owner, *members]))
    attach_products(product_users, items)
    groups, done_items = group_items(items)
    return render(
        request,
        "app/shopping_list.html",
        {
            "recipe_suggestions": recipe_suggestions(request.user, items),
            "active_page": "tools",
            "shopping_form": form,
            "item_count": len(items),
            "groups": groups,
            "done_items": done_items,
            "suggestions": SUGGESTIONS,
            "list_owner_name": display_name(list_owner),
            "is_own_list": is_own,
            "list_query": "" if is_own else f"?list={list_owner.pk}",
            "poll_url": f"{page_url}{'&' if '?' in page_url else '?'}version=1",
            "list_tabs": [
                {
                    "label": "Mein Zettel" if owner == request.user else f"Von {display_name(owner)}",
                    "url": _shopping_list_url(request, owner),
                    "active": owner == list_owner,
                }
                for owner in shopping_list_owners(request.user)
            ],
            "members": [{"id": member.pk, "name": display_name(member)} for member in members],
            "is_shared": bool(members),
            "list_version": version,
            "share_error": share_error,
        },
    )


@login_required
@require_POST
def shopping_scan(request):
    """One barcode from the scanner dialog: ticks off or adds the product, as JSON."""
    if not feature_enabled("tools"):
        return disabled_feature_response(request, "tools", json_response=True)
    list_owner = list_owner_for(request.user, request.GET.get("list"))
    if list_owner is None:
        message = "Dieser Einkaufszettel ist nicht (mehr) mit dir geteilt."
        return JsonResponse({"status": "error", "message": message}, status=404)
    status, result = scan_barcode(
        request.user,
        request.POST.get("barcode", "")[:40],
        request.POST.get("mode", ""),
        request.POST.get("name", "")[:500],
        list_owner=list_owner,
    )
    return JsonResponse(result, status=status)


def _shopping_list_options(user):
    return [
        {
            "value": "" if owner == user else owner.pk,
            "label": "Mein Zettel" if owner == user else f"Zettel von {display_name(owner)}",
        }
        for owner in shopping_list_owners(user)
    ]


def _week_value(day):
    return "{}-W{:02d}".format(*day.isocalendar()[:2])


def _handle_meal_plan_post(request, form_name, week_start):
    """The meal plan's form branches on the recipes page; returns the redirect to the shown week."""
    week_url = f"{reverse('recipes')}?week={_week_value(week_start)}"
    if form_name == "meal_plan_add":
        recipe = Recipe.objects.filter(owner=request.user, pk=posted_id(request, "recipe_id")).first()
        try:
            day = date.fromisoformat(request.POST.get("date", ""))
        except ValueError:
            day = None
        if recipe is None or day is None:
            django_messages.error(request, "Bitte ein Rezept und einen Tag wählen.")
        elif error := plan_recipe(request.user, recipe, day):
            django_messages.error(request, error)
    elif form_name == "meal_plan_remove":
        MealPlanEntry.objects.filter(owner=request.user, pk=posted_id(request, "entry_id")).delete()
    elif form_name == "meal_plan_servings":
        servings = request.POST.get("servings", "")
        if servings.isdigit() and 1 <= int(servings) <= 99:
            MealPlanEntry.objects.filter(owner=request.user, pk=posted_id(request, "entry_id")).update(
                servings=int(servings)
            )
        else:
            django_messages.error(request, "Bitte zwischen 1 und 99 Portionen angeben.")
    elif form_name == "meal_plan_to_shopping":
        list_owner = list_owner_for(request.user, request.POST.get("list"))
        if list_owner is None:
            django_messages.error(request, "Dieser Einkaufszettel ist nicht (mehr) mit dir geteilt.")
            return redirect(week_url)
        count, error = add_week_to_list(request.user, week_start, list_owner)
        if error:
            django_messages.error(request, error)
        elif count:
            django_messages.success(
                request, f"Zutaten aus {count} Rezept(en) auf den Einkaufszettel gesetzt."
            )
        else:
            django_messages.info(request, "Für diese Woche ist noch nichts geplant.")
    return redirect(week_url)


def _import_recipe(user, raw_url):
    """Creates the recipe found at `raw_url`; returns (recipe, None) or (None, error message)."""
    if Recipe.objects.filter(owner=user).count() >= MAX_RECIPES:
        return None, f"Du kannst höchstens {MAX_RECIPES} Rezepte speichern."
    try:
        url, fields = fetch_recipe_for(user, raw_url)
    except FetchError as error:
        return None, str(error)
    form = RecipeForm({**fields, "servings": fields["servings"] or ""})
    if not form.is_valid():
        return None, "Das Rezept auf der Seite ließ sich nicht übernehmen."
    recipe = form.save(commit=False)
    recipe.owner = user
    recipe.source_url = url
    recipe.save()
    return recipe, None


@login_required
def recipes(request):
    if not feature_enabled("tools"):
        return disabled_feature_response(request, "tools")

    form = RecipeForm()
    import_url = ""
    import_error = ""
    form_name = request.POST.get("form_name") if request.method == "POST" else None
    week_start = week_start_for(request.POST.get("week") or request.GET.get("week"), request.user)
    if form_name and form_name.startswith("meal_plan_"):
        return _handle_meal_plan_post(request, form_name, week_start)
    if form_name == "recipe_create":
        form = RecipeForm(request.POST)
        if Recipe.objects.filter(owner=request.user).count() >= MAX_RECIPES:
            form.add_error(None, f"Du kannst höchstens {MAX_RECIPES} Rezepte speichern.")
        elif form.is_valid():
            recipe = form.save(commit=False)
            recipe.owner = request.user
            recipe.save()
            return redirect("recipe_detail", recipe_id=recipe.pk)
    elif form_name == "recipe_import":
        import_url = request.POST.get("url", "").strip()[:500]
        recipe, import_error = _import_recipe(request.user, import_url)
        if recipe:
            django_messages.success(request, "Rezept importiert. Prüf kurz Zutaten und Zubereitung.")
            return redirect("recipe_detail", recipe_id=recipe.pk)

    today = localtime_for_user(profile_or_user=request.user).date()
    plan_days = meal_plan_week(request.user, week_start)
    for day in plan_days:
        day["label"] = format_user_date(day["date"], request.user, include_year=False)
        day["is_today"] = day["date"] == today
    return render(
        request,
        "app/recipes.html",
        {
            "active_page": "tools",
            "form": form,
            "import_url": import_url,
            "import_error": import_error,
            "plan_days": plan_days,
            "week": _week_value(week_start),
            "week_label": f"KW {week_start.isocalendar()[1]}",
            "previous_week": _week_value(week_start - timedelta(days=7)),
            "next_week": _week_value(week_start + timedelta(days=7)),
            "is_current_week": week_start <= today < week_start + timedelta(days=7),
            "shopping_lists": _shopping_list_options(request.user),
            "recipe_choices": Recipe.objects.filter(owner=request.user).only("id", "title"),
            "recipes": [
                {
                    "id": recipe.pk,
                    "title": recipe.title,
                    "servings": recipe.servings,
                    "ingredient_count": sum(
                        "heading" not in row for row in ingredient_rows(recipe.ingredients)
                    ),
                }
                for recipe in Recipe.objects.filter(owner=request.user)
            ],
        },
    )


def _wanted_servings(recipe, raw):
    """The servings to show the recipe for, or None for its own number (or when it has none)."""
    if not recipe.servings or not (raw or "").isdigit() or not 1 <= int(raw) <= 99:
        return None
    return None if int(raw) == recipe.servings else int(raw)


@login_required
def recipe_detail(request, recipe_id):
    if not feature_enabled("tools"):
        return disabled_feature_response(request, "tools")
    recipe = get_object_or_404(Recipe, owner=request.user, pk=recipe_id)
    servings = _wanted_servings(recipe, request.POST.get("servings") or request.GET.get("servings"))
    factor = Fraction(servings, recipe.servings) if servings else 1
    detail_url = reverse("recipe_detail", args=[recipe.pk]) + (f"?servings={servings}" if servings else "")

    form = RecipeForm(instance=recipe)
    form_name = request.POST.get("form_name") if request.method == "POST" else None
    if form_name == "recipe_update":
        form = RecipeForm(request.POST, instance=recipe)
        if form.is_valid():
            form.save()
            django_messages.success(request, "Rezept gespeichert.")
            return redirect("recipe_detail", recipe_id=recipe.pk)
    elif form_name == "recipe_delete":
        trashed_message(request, trash_recipe(request.user, recipe), "Rezept in den Papierkorb gelegt.")
        return redirect("recipes")
    elif form_name == "recipe_to_shopping":
        list_owner = list_owner_for(request.user, request.POST.get("list"))
        if list_owner is None:
            django_messages.error(request, "Dieser Einkaufszettel ist nicht (mehr) mit dir geteilt.")
            return redirect(detail_url)
        indexes = [int(value) for value in request.POST.getlist("ingredient") if value.isdigit()]
        added, error = add_ingredients_to_list(recipe, indexes, list_owner, factor)
        if added:
            django_messages.success(request, f"{added} Zutat(en) auf den Einkaufszettel gesetzt.")
        if error:
            django_messages.error(request, error)
        elif not added:
            django_messages.info(request, "Keine Zutat ausgewählt.")
        return redirect(detail_url)

    return render(
        request,
        "app/recipe_detail.html",
        {
            "active_page": "tools",
            "recipe": recipe,
            "source_host": urlsplit(recipe.source_url).hostname if recipe.source_url else "",
            "form": form,
            "ingredients": display_ingredients(recipe.ingredients, factor),
            "servings": servings or recipe.servings,
            "is_scaled": factor != 1,
            "shopping_lists": _shopping_list_options(request.user),
            "edit_open": form.errors or not (recipe.ingredients or recipe.instructions),
            "steps": instruction_steps(recipe.instructions),
        },
    )


@login_required
def focus_timer(request):
    if not feature_enabled("tools"):
        return disabled_feature_response(request, "tools", json_response=request.method == "POST")
    tasks_enabled = feature_enabled("tasks")
    if request.method == "POST":
        # focus_timer.js books a running focus block on the chosen task's time tracking.
        if not tasks_enabled:
            return disabled_feature_response(request, "tasks", json_response=True)
        task = visible_tasks(request.user).filter(pk=posted_id(request, "task_id"), is_done=False).first()
        if task is None:
            return JsonResponse({"error": "Diese Aufgabe wurde nicht gefunden."}, status=404)
        if request.POST.get("action") == "start":
            start_timer(request.user, task)
        else:
            # Only the block's own timer stops; one started elsewhere on another task keeps running.
            entry = running_entry(request.user)
            if entry is not None and entry.task_id == task.pk:
                stop_timer(request.user)
        return JsonResponse({"ok": True})
    focus_tasks = (
        list(visible_tasks(request.user).filter(is_done=False).order_by("title")[:200])
        if tasks_enabled
        else None
    )
    return render(request, "app/focus_timer.html", {"active_page": "tools", "focus_tasks": focus_tasks})


@login_required
def uml_diagrams(request):
    if not feature_enabled("tools"):
        return disabled_feature_response(request, "tools")

    form_name = request.POST.get("form_name") if request.method == "POST" else None
    if form_name == "uml_create":
        try:
            title = _clean_title(request.POST.get("title"))
        except ValidationError as error:
            django_messages.error(request, " ".join(error.messages))
            return redirect("uml_diagrams")
        diagram = UmlDiagram.objects.create(owner=request.user, title=title)
        return redirect("uml_diagram_editor", diagram_id=diagram.pk)
    if form_name == "uml_duplicate":
        source = get_object_or_404(UmlDiagram, owner=request.user, pk=_posted_diagram_id(request))
        copy_title = f"{source.title} (Kopie)"[:UML_TITLE_MAX_LENGTH]
        diagram = UmlDiagram.objects.create(owner=request.user, title=copy_title, document=source.document)
        django_messages.success(request, "Diagramm dupliziert.")
        return redirect("uml_diagram_editor", diagram_id=diagram.pk)
    if form_name == "uml_delete":
        item = trash_tool_item(request.user, TrashedItem.KIND_UML, _posted_diagram_id(request))
        if item is not None:
            trashed_message(request, item, "Diagramm in den Papierkorb gelegt.")
        return redirect("uml_diagrams")

    diagrams = [
        {
            "id": diagram.pk,
            "title": diagram.title,
            "class_count": len(diagram.document.get("classes", [])),
            "relation_count": len(diagram.document.get("relations", [])),
            "updated_label": format_user_datetime(diagram.updated_at, request.user),
        }
        for diagram in UmlDiagram.objects.filter(owner=request.user)
    ]
    return render(
        request,
        "app/uml_diagrams.html",
        {"active_page": "tools", "diagrams": diagrams, "title_max_length": UML_TITLE_MAX_LENGTH},
    )


@login_required
def uml_diagram_editor(request, diagram_id):
    if not feature_enabled("tools"):
        return disabled_feature_response(request, "tools")
    diagram = get_object_or_404(UmlDiagram, owner=request.user, pk=diagram_id)
    return render(
        request,
        "app/uml_editor.html",
        {
            "active_page": "tools",
            "diagram": diagram,
            "diagram_payload": {"id": diagram.pk, "title": diagram.title, "document": diagram.document},
            "title_max_length": UML_TITLE_MAX_LENGTH,
        },
    )


@login_required
@require_http_methods(["PUT"])
def uml_diagram_api(request, diagram_id):
    if not feature_enabled("tools"):
        return disabled_feature_response(request, "tools", json_response=True)
    diagram = UmlDiagram.objects.filter(owner=request.user, pk=diagram_id).first()
    if diagram is None:
        return JsonResponse({"ok": False, "error": "Diagramm nicht gefunden."}, status=404)

    try:
        payload = json.loads(request.body.decode("utf-8"))
    except (ValueError, RecursionError):  # ValueError covers bad encoding, bad JSON and giant integers.
        return JsonResponse({"ok": False, "error": "Die Anfrage muss gültiges JSON sein."}, status=400)
    if not isinstance(payload, dict):
        return JsonResponse({"ok": False, "error": "Die Anfrage ist ungültig."}, status=400)

    try:
        title = _clean_title(payload.get("title"))
        document = validate_uml_document(payload.get("document"))
    except ValidationError as error:
        return JsonResponse({"ok": False, "error": " ".join(error.messages)}, status=400)

    diagram.title = title
    diagram.document = document
    diagram.save(update_fields=["title", "document", "updated_at"])
    return JsonResponse({"ok": True, "updated_label": format_user_datetime(diagram.updated_at, request.user)})


@login_required
def whiteboards(request):
    if not feature_enabled("tools"):
        return disabled_feature_response(request, "tools")

    form_name = request.POST.get("form_name") if request.method == "POST" else None
    if form_name == "whiteboard_create":
        try:
            title = _clean_title(request.POST.get("title"))
        except ValidationError as error:
            django_messages.error(request, " ".join(error.messages))
            return redirect("whiteboards")
        document = whiteboard_template_document(request.POST.get("template", "blank"))
        board = Whiteboard.objects.create(owner=request.user, title=title, document=document)
        return redirect("whiteboard_editor", board_id=board.pk)
    if form_name == "whiteboard_duplicate":
        source = get_object_or_404(accessible_whiteboards(request.user), pk=posted_id(request, "board_id"))
        copy_title = f"{source.title} (Kopie)"[:UML_TITLE_MAX_LENGTH]
        try:
            with transaction.atomic():
                board = Whiteboard.objects.create(
                    owner=request.user, title=copy_title, document=source.document
                )
                copy_whiteboard_images(source, board, request.user)
        except ValidationError as error:
            django_messages.error(request, " ".join(error.messages))
            return redirect("whiteboards")
        django_messages.success(request, "Whiteboard dupliziert.")
        return redirect("whiteboard_editor", board_id=board.pk)
    if form_name == "whiteboard_delete":
        item = trash_tool_item(request.user, TrashedItem.KIND_WHITEBOARD, posted_id(request, "board_id"))
        if item is not None:
            trashed_message(request, item, "Whiteboard in den Papierkorb gelegt.")
        return redirect("whiteboards")
    if form_name == "whiteboard_share":
        board = get_object_or_404(Whiteboard, owner=request.user, pk=posted_id(request, "board_id"))
        error = share_whiteboard(board, request.POST.get("identifier", "")[:254])
        if error:
            django_messages.error(request, error)
        else:
            django_messages.success(request, "Das Whiteboard ist jetzt geteilt.")
        return redirect(f"{reverse('whiteboards')}#board-{board.pk}")
    if form_name == "whiteboard_unshare":
        board = get_object_or_404(Whiteboard, owner=request.user, pk=posted_id(request, "board_id"))
        user_id = posted_id(request, "user_id")
        if user_id is not None:
            end_whiteboard_share(board.pk, user_id)
        return redirect(f"{reverse('whiteboards')}#board-{board.pk}")
    if form_name == "whiteboard_leave":
        board_id = posted_id(request, "board_id")
        if board_id is not None:
            end_whiteboard_share(board_id, request.user.pk)
        return redirect("whiteboards")

    boards = list(
        accessible_whiteboards(request.user)
        .select_related("owner__profile")
        .prefetch_related("shares__user__profile")
    )
    items = [
        {
            "id": board.pk,
            "title": board.title,
            "element_count": len(board.document.get("elements", [])),
            "preview": whiteboard_preview_svg(board.document),
            "updated_label": format_user_datetime(board.updated_at, request.user),
            "is_own": board.owner_id == request.user.pk,
            "owner_name": display_name(board.owner),
            "members": [
                {"id": share.user_id, "name": display_name(share.user)} for share in board.shares.all()
            ],
        }
        for board in boards
    ]
    return render(
        request,
        "app/whiteboards.html",
        {
            "active_page": "tools",
            "boards": items,
            "title_max_length": UML_TITLE_MAX_LENGTH,
            "templates": [(key, label) for key, (label, _build) in WHITEBOARD_TEMPLATES.items()],
        },
    )


def _whiteboard_payload(board):
    return {"id": board.pk, "title": board.title, "document": board.document, "revision": board.revision}


@login_required
def whiteboard_editor(request, board_id):
    if not feature_enabled("tools"):
        return disabled_feature_response(request, "tools")
    board = get_object_or_404(accessible_whiteboards(request.user), pk=board_id)
    return render(
        request,
        "app/whiteboard_editor.html",
        {
            "active_page": "tools",
            "board": board,
            "board_payload": _whiteboard_payload(board),
            # Only shared boards poll for the others' changes.
            "is_shared": board.shares.exists(),
            "title_max_length": UML_TITLE_MAX_LENGTH,
        },
    )


@login_required
@require_http_methods(["POST"])
def whiteboard_sync_api(request, board_id):
    if not feature_enabled("tools"):
        return disabled_feature_response(request, "tools", json_response=True)
    headers = {"Cache-Control": "no-store"}
    try:
        payload = json.loads(request.body.decode("utf-8"))
    except (ValueError, RecursionError):
        return JsonResponse({"ok": False, "error": "Die Anfrage muss gültiges JSON sein."}, status=400)
    if not isinstance(payload, dict):
        return JsonResponse({"ok": False, "error": "Die Anfrage ist ungültig."}, status=400)
    try:
        result = sync_whiteboard(
            board_id,
            request.user,
            version=payload.get("version"),
            tab=payload.get("tab"),
            ops=payload.get("ops"),
            pointer=payload.get("pointer"),
            drawing=payload.get("drawing"),
            laser=payload.get("laser"),
        )
    except ValidationError as error:
        return JsonResponse({"ok": False, "error": " ".join(error.messages)}, status=400, headers=headers)
    if result is None:
        return JsonResponse({"ok": False, "error": "Whiteboard nicht gefunden."}, status=404, headers=headers)
    return JsonResponse({"ok": True, **result}, headers=headers)


@login_required
@require_http_methods(["POST"])
def whiteboard_image_upload_api(request, board_id):
    """Stores a picture for the board; the editor then adds an "image" element pointing at it."""
    if not feature_enabled("tools"):
        return disabled_feature_response(request, "tools", json_response=True)
    board = accessible_whiteboards(request.user).filter(pk=board_id).first()
    if board is None:
        return JsonResponse({"ok": False, "error": "Whiteboard nicht gefunden."}, status=404)
    try:
        image = add_whiteboard_image(board, request.user, request.FILES.get("file"))
    except ValidationError as error:
        return JsonResponse({"ok": False, "error": " ".join(error.messages)}, status=400)
    return JsonResponse({"ok": True, "file": str(image.file_id)}, status=201)


@login_required
@require_http_methods(["GET"])
def whiteboard_image(request, board_id, file_id):
    """A board's picture, only for the board's members."""
    if not feature_enabled("tools"):
        return disabled_feature_response(request, "tools")
    image = get_object_or_404(
        WhiteboardImage, file_id=file_id, board_id=board_id, board__in=accessible_whiteboards(request.user)
    )
    response = FileResponse(image.file.open("rb"), content_type=image.content_type)
    response["X-Content-Type-Options"] = "nosniff"
    patch_cache_control(response, private=True, max_age=7 * 24 * 3600)
    return response


@login_required
@require_http_methods(["GET", "POST"])
def whiteboard_comments_api(request, board_id):
    """GET lists the board's comment threads; POST {action: add|resolve|reopen|delete} changes them."""
    if not feature_enabled("tools"):
        return disabled_feature_response(request, "tools", json_response=True)
    headers = {"Cache-Control": "no-store"}
    board = accessible_whiteboards(request.user).filter(pk=board_id).first()
    if board is None:
        return JsonResponse({"ok": False, "error": "Whiteboard nicht gefunden."}, status=404, headers=headers)
    if request.method == "POST":
        try:
            payload = json.loads(request.body.decode("utf-8"))
        except (ValueError, RecursionError):
            return JsonResponse({"ok": False, "error": "Die Anfrage muss gültiges JSON sein."}, status=400)
        action = payload.get("action") if isinstance(payload, dict) else None
        try:
            if action == "add":
                comment = add_comment(
                    board,
                    request.user,
                    body=payload.get("body"),
                    x=payload.get("x"),
                    y=payload.get("y"),
                    thread_id=payload.get("thread_id"),
                )
                created = comment.parent_id or comment.pk
            elif action in ("resolve", "reopen"):
                set_resolved(board, payload.get("thread_id"), action == "resolve")
                created = None
            elif action == "delete":
                delete_comment(board, request.user, payload.get("comment_id"))
                created = None
            else:
                raise ValidationError("Unbekannte Aktion.")
        except PermissionDenied as error:
            return JsonResponse({"ok": False, "error": str(error)}, status=403, headers=headers)
        except ValidationError as error:
            return JsonResponse({"ok": False, "error": " ".join(error.messages)}, status=400, headers=headers)
        return JsonResponse(
            {"ok": True, "thread_id": created, "threads": comment_threads(board, request.user)},
            headers=headers,
        )
    return JsonResponse({"ok": True, "threads": comment_threads(board, request.user)}, headers=headers)


@login_required
@require_http_methods(["GET", "PUT"])
def whiteboard_api(request, board_id):
    if not feature_enabled("tools"):
        return disabled_feature_response(request, "tools", json_response=True)
    headers = {"Cache-Control": "no-store"}
    if request.method == "GET":
        board = accessible_whiteboards(request.user).filter(pk=board_id).first()
        if board is None:
            return JsonResponse(
                {"ok": False, "error": "Whiteboard nicht gefunden."}, status=404, headers=headers
            )
        # The editor polls this; the document only travels when it changed since `?revision=`.
        known = request.GET.get("revision", "")
        if known.isdigit() and int(known) == board.revision:
            return JsonResponse({"ok": True, "revision": board.revision}, headers=headers)
        return JsonResponse({"ok": True, "board": _whiteboard_payload(board)}, headers=headers)

    try:
        payload = json.loads(request.body.decode("utf-8"))
    except (ValueError, RecursionError):  # ValueError covers bad encoding, bad JSON and giant integers.
        return JsonResponse({"ok": False, "error": "Die Anfrage muss gültiges JSON sein."}, status=400)
    if not isinstance(payload, dict):
        return JsonResponse({"ok": False, "error": "Die Anfrage ist ungültig."}, status=400)
    base_revision = payload.get("base_revision")
    if type(base_revision) is not int:
        return JsonResponse({"ok": False, "error": "Die Revision fehlt."}, status=400)

    try:
        title = _clean_title(payload.get("title"))
        document = validate_whiteboard_document(payload.get("document"))
    except ValidationError as error:
        return JsonResponse({"ok": False, "error": " ".join(error.messages)}, status=400)

    try:
        board = save_whiteboard(
            board_id,
            request.user,
            title=title,
            document=document,
            base_revision=base_revision,
            force=payload.get("conflict_resolution") is True,
        )
    except WhiteboardConflictError as conflict:
        return JsonResponse(
            {"ok": False, "error": "revision_conflict", "board": _whiteboard_payload(conflict.board)},
            status=409,
        )
    if board is None:
        return JsonResponse({"ok": False, "error": "Whiteboard nicht gefunden."}, status=404)
    return JsonResponse(
        {
            "ok": True,
            "revision": board.revision,
            "updated_label": format_user_datetime(board.updated_at, request.user),
        }
    )


@login_required
def contracts(request):
    if not feature_enabled("tools"):
        return disabled_feature_response(request, "tools")
    today = localtime_for_user(profile_or_user=request.user).date()
    new_values = {
        "start_date": today,
        "category": "other",
        "interval": Contract.INTERVAL_MONTHLY,
        "amount": "",
    }
    form_errors = []
    if request.method == "POST":
        form_name = request.POST.get("form_name")
        contract = Contract.objects.filter(owner=request.user, pk=posted_id(request, "contract_id")).first()
        if form_name == "contract_save":
            form = ContractForm(request.POST, instance=contract)
            if contract is None and Contract.objects.filter(owner=request.user).count() >= MAX_CONTRACTS:
                form_errors = [f"Du kannst höchstens {MAX_CONTRACTS} Verträge anlegen."]
            elif form.is_valid():
                saved = form.save(commit=False)
                saved.owner = request.user
                saved.save()
                django_messages.success(request, "Vertrag gespeichert.")
                return redirect(f"{reverse('contracts')}#contract-{saved.pk}")
            else:
                form_errors = [error for errors in form.errors.values() for error in errors]
            if contract is not None:
                django_messages.error(request, " ".join(form_errors))
                return redirect("contracts")
            new_values = {key: request.POST.get(key, "") for key in ContractForm.Meta.fields}
        elif contract is not None and form_name == "contract_cancel":
            contract.cancelled_on = today
            contract.save(update_fields=["cancelled_on"])
            ends = end_date(contract)
            django_messages.success(request, f"Als gekündigt markiert – läuft bis {ends:%d.%m.%Y}.")
            return redirect("contracts")
        elif contract is not None and form_name == "contract_reactivate":
            contract.cancelled_on = None
            contract.save(update_fields=["cancelled_on"])
            return redirect("contracts")
        elif contract is not None and form_name in ("contract_file_add", "contract_file_delete"):
            if form_name == "contract_file_delete":
                contract.files.filter(pk=posted_id(request, "file_id")).delete()
            elif error := add_contract_files(contract, request.FILES.getlist("files")):
                django_messages.error(request, error)
            return redirect(f"{reverse('contracts')}#contract-{contract.pk}")
        elif contract is not None and form_name == "contract_delete":
            item = trash_tool_item(request.user, TrashedItem.KIND_CONTRACT, contract.pk)
            if item is not None:
                trashed_message(request, item, "Vertrag in den Papierkorb gelegt.")
            return redirect("contracts")
        else:
            return redirect("contracts")
    return render(
        request,
        "app/contracts.html",
        {
            "active_page": "tools",
            **contracts_overview(request.user, today),
            "new_values": new_values,
            "form_errors": form_errors,
            "category_choices": Contract.CATEGORY_CHOICES,
            "interval_choices": Contract.INTERVAL_CHOICES,
            "file_accept": CONTRACT_FILE_ACCEPT,
        },
    )


@login_required
@require_http_methods(["GET"])
def contract_file(request, file_id):
    """A file on one of the user's contracts, opened in the browser."""
    if not feature_enabled("tools"):
        return disabled_feature_response(request, "tools")
    file = get_object_or_404(ContractFile, file_id=file_id, contract__owner=request.user)
    return attachment_response(request, file, "inline")
