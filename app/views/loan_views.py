from django.contrib import messages as django_messages
from django.contrib.auth.decorators import login_required
from django.shortcuts import redirect, render
from django.urls import reverse

from app.forms import LoanForm
from app.models import Contact, Loan, TrashedItem
from app.services.loans import MAX_LOANS, loans_overview
from app.services.system_settings import disabled_feature_response, feature_enabled
from app.services.trash import trash_tool_item
from app.services.user_preferences import localtime_for_user
from app.views.navigation import posted_id
from app.views.trash_views import trashed_message


@login_required
def loans(request):
    if not feature_enabled("tools"):
        return disabled_feature_response(request, "tools")
    today = localtime_for_user(profile_or_user=request.user).date()
    own = Loan.objects.filter(owner=request.user)
    new_values = {"direction": Loan.DIRECTION_LENT, "lent_on": today.isoformat()}
    # "Verleihen oder leihen" on a contact card opens the form with that person filled in.
    contact_id = request.GET.get("contact", "")
    if contact_id.isdigit():
        contact = Contact.objects.filter(owner=request.user, pk=contact_id).first()
        if contact is not None:
            new_values["person"] = contact.name
    form_errors = []
    if request.method == "POST":
        form_name = request.POST.get("form_name")
        loan = own.filter(pk=posted_id(request, "loan_id")).first()
        if form_name == "loan_save":
            form = LoanForm(request.POST, instance=loan)
            if loan is None and own.count() >= MAX_LOANS:
                form_errors = [f"Du kannst höchstens {MAX_LOANS} Einträge anlegen."]
            elif form.is_valid():
                saved = form.save(commit=False)
                saved.owner = request.user
                saved.save()
                django_messages.success(request, "Gespeichert.")
                return redirect(f"{reverse('loans')}#loan-{saved.pk}")
            else:
                form_errors = [error for errors in form.errors.values() for error in errors]
            if loan is not None:
                django_messages.error(request, " ".join(form_errors))
                return redirect("loans")
            new_values = {key: request.POST.get(key, "") for key in LoanForm.Meta.fields}
        elif loan is not None and form_name in {"loan_return", "loan_reopen"}:
            loan.returned_on = today if form_name == "loan_return" else None
            loan.save(update_fields=["returned_on", "updated_at"])
            django_messages.success(
                request, f"„{loan.item}“ {'ist zurück' if loan.returned_on else 'ist wieder offen'}."
            )
            return redirect("loans")
        elif loan is not None and form_name == "loan_delete":
            item = trash_tool_item(request.user, TrashedItem.KIND_LOAN, loan.pk)
            if item is not None:
                trashed_message(request, item, f"„{loan.item}“ in den Papierkorb gelegt.")
            return redirect("loans")
        else:
            return redirect("loans")

    query = request.GET.get("q", "").strip()
    return render(
        request,
        "app/loans.html",
        {
            "active_page": "tools",
            **loans_overview(request.user, today, query),
            "query": query,
            "new_values": new_values,
            "form_errors": form_errors,
            "directions": Loan.DIRECTION_CHOICES,
        },
    )
