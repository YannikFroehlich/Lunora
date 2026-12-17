from django.contrib import messages as django_messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.http import HttpResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.http import require_GET

from app.forms import ContactForm
from app.models import Contact, TrashedItem
from app.services.contacts import (
    MAX_CONTACTS,
    MONTH_CHOICES,
    contacts_overview,
    export_vcard_file,
    import_vcard_file,
)
from app.services.system_settings import disabled_feature_response, feature_enabled
from app.services.trash import trash_tool_item
from app.services.user_preferences import localtime_for_user
from app.views.navigation import posted_id
from app.views.trash_views import trashed_message


def _form_errors(form):
    return [error for errors in form.errors.values() for error in errors]


@login_required
def contacts(request):
    if not feature_enabled("tools"):
        return disabled_feature_response(request, "tools")
    today = localtime_for_user(profile_or_user=request.user).date()
    own = Contact.objects.filter(owner=request.user)
    new_values = {"remind_days": 0}
    form_errors = []
    if request.method == "POST":
        form_name = request.POST.get("form_name")
        contact = own.filter(pk=posted_id(request, "contact_id")).first()
        if form_name == "contact_save":
            form = ContactForm(request.POST, instance=contact)
            if contact is None and own.count() >= MAX_CONTACTS:
                form_errors = [f"Du kannst höchstens {MAX_CONTACTS} Kontakte anlegen."]
            elif form.is_valid():
                saved = form.save(commit=False)
                saved.owner = request.user
                saved.save()
                django_messages.success(request, "Kontakt gespeichert.")
                return redirect(f"{reverse('contacts')}#contact-{saved.pk}")
            else:
                form_errors = _form_errors(form)
            if contact is not None:
                django_messages.error(request, " ".join(form_errors))
                return redirect("contacts")
            new_values = {key: request.POST.get(key, "") for key in ContactForm.Meta.fields}
            for key in ("birth_day", "birth_month", "birth_year", "remind_days"):
                new_values[key] = int(new_values[key]) if new_values[key].isdigit() else None
        elif contact is not None and form_name == "contact_delete":
            item = trash_tool_item(request.user, TrashedItem.KIND_CONTACT, contact.pk)
            if item is not None:
                trashed_message(request, item, f"„{contact.name}“ in den Papierkorb gelegt.")
            return redirect("contacts")
        elif form_name == "contact_import":
            _import(request)
            return redirect("contacts")
        else:
            return redirect("contacts")

    query = request.GET.get("q", "").strip()
    return render(
        request,
        "app/contacts.html",
        {
            "active_page": "tools",
            **contacts_overview(request.user, today, query),
            "query": query,
            "new_values": new_values,
            "form_errors": form_errors,
            "months": MONTH_CHOICES,
            "remind_choices": Contact.REMIND_CHOICES,
        },
    )


def _import(request):
    uploaded = request.FILES.get("vcard_file")
    if uploaded is None:
        django_messages.error(request, "Bitte wähle eine vCard-Datei aus.")
        return
    try:
        imported, skipped = import_vcard_file(request.user, uploaded)
    except ValidationError as error:
        django_messages.error(request, " ".join(error.messages))
        return
    text = f"{imported} Kontakt(e) importiert."
    if skipped:
        text += (
            f" {skipped} übersprungen (ohne Namen, schon vorhanden oder Limit von {MAX_CONTACTS} erreicht)."
        )
    django_messages.success(request, text)


@login_required
@require_GET
def contacts_export(request):
    if not feature_enabled("tools"):
        return disabled_feature_response(request, "tools")
    response = HttpResponse(
        export_vcard_file(Contact.objects.filter(owner=request.user).order_by("name", "id")),
        content_type="text/vcard; charset=utf-8",
    )
    response["Content-Disposition"] = 'attachment; filename="lunora-kontakte.vcf"'
    response["Cache-Control"] = "private, no-store"
    return response
