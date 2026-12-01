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


def _row(loan, today, user):
    label, is_due = due_label(loan, today, user)
    return {
        "loan": loan,
        "lent_label": format_user_date(loan.lent_on, user),
        "due_label": label,
        "is_due": is_due,
    }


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
    lent = [_row(loan, today, user) for loan in open_loans if loan.direction == Loan.DIRECTION_LENT]
    borrowed = [_row(loan, today, user) for loan in open_loans if loan.direction == Loan.DIRECTION_BORROWED]
    return {
        "lent": lent,
        "borrowed": borrowed,
        "returned": [
            {**_row(loan, today, user), "returned_label": format_user_date(loan.returned_on, user)}
            for loan in returned
        ],
        "due_count": sum(row["is_due"] for row in lent + borrowed),
        "loan_total": own.count(),
        "person_names": list(Contact.objects.filter(owner=user).values_list("name", flat=True)),
    }
