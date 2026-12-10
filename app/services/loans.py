"""Lent and borrowed things: what is still out, what is overdue, and what came back.

`materialize_due_loan_reminders` (notifications.py) puts one inbox row per open loan and return
date once that date is reached; changing the date warns again.
"""

from app.models import Contact, Loan
from app.services.note_search import filter_by_query
from app.services.user_preferences import format_user_date

MAX_LOANS = 1000
RETURNED_SHOWN = 50
SEARCH_FIELDS = ["item", "person", "notes"]


def person_key(name):
    """The person is plain text; a loan belongs to the contact whose name gives the same key."""
    return " ".join(name.split()).casefold()


def due_label(loan, today, user):
    """("überfällig seit 3 Tagen", True) / ("Rückgabe heute", True) / ("bis 15.03.2027", False)."""
    if loan.due_on is None:
        return "", False
    days = (loan.due_on - today).days
    if days < 0:
        return ("seit gestern überfällig" if days == -1 else f"seit {-days} Tagen überfällig"), True
    if days == 0:
        return "Rückgabe heute", True
    if days == 1:
        return "Rückgabe morgen", False
    return f"bis {format_user_date(loan.due_on, user)}", False


def loan_row(loan, today, user, contact_ids=None):
    label, is_due = due_label(loan, today, user)
    return {
        "loan": loan,
        "lent_label": format_user_date(loan.lent_on, user),
        "due_label": label,
        "is_due": is_due,
        "contact_id": (contact_ids or {}).get(person_key(loan.person)),
    }


def open_loans_by_person(user, today):
    """Open loans as rows, grouped by `person_key`, oldest first: the contact page's view of them."""
    grouped = {}
    for loan in Loan.objects.filter(owner=user, returned_on__isnull=True).order_by("lent_on", "id"):
        grouped.setdefault(person_key(loan.person), []).append(loan_row(loan, today, user))
    return grouped


def loans_overview(user, today, query=""):
    """Open loans per direction (due first), the last returned ones, contact names for the person
    field and the counts; `query` uses the search syntax."""
    own = Loan.objects.filter(owner=user)
    shown = filter_by_query(own, query, SEARCH_FIELDS) if query else own
    open_loans = sorted(
        shown.filter(returned_on__isnull=True),
        key=lambda loan: (loan.due_on is None, loan.due_on or loan.lent_on, loan.pk),
    )
    returned = shown.filter(returned_on__isnull=False).order_by("-returned_on", "-id")[:RETURNED_SHOWN]
    contacts = list(Contact.objects.filter(owner=user).values_list("pk", "name"))
    contact_ids = {person_key(name): pk for pk, name in contacts}

    def as_row(loan):
        return loan_row(loan, today, user, contact_ids)

    lent = [as_row(loan) for loan in open_loans if loan.direction == Loan.DIRECTION_LENT]
    borrowed = [as_row(loan) for loan in open_loans if loan.direction == Loan.DIRECTION_BORROWED]
    return {
        "lent": lent,
        "borrowed": borrowed,
        "returned": [
            {**as_row(loan), "returned_label": format_user_date(loan.returned_on, user)} for loan in returned
        ],
        "due_count": sum(row["is_due"] for row in lent + borrowed),
        "loan_total": own.count(),
        "person_names": [name for _pk, name in contacts],
    }
