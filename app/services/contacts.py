"""Address book with birthdays: upcoming birthdays, calendar markers and vCard import/export.

A birthday is day and month plus an optional year. A 29 February birthday falls on 28 February in
other years. `materialize_due_birthday_reminders` (notifications.py) puts one inbox row per contact
and year `remind_days` before the day; the calendar (`birthdays_between`) and its feed
(`_ics_birthday_lines` in calendar_service.py) show birthdays while `tools` is on.
"""

import calendar
from datetime import date

from django.core.exceptions import ValidationError
from django.core.validators import validate_email

from app.models import Contact
from app.services.calendar_service import _ics_escape, _ics_fold
from app.services.loans import open_loans_by_person, person_key
from app.services.note_search import filter_by_query
from app.services.user_preferences import format_user_date

MAX_CONTACTS = 1000
MAX_IMPORT_BYTES = 2 * 1024 * 1024
UPCOMING_DAYS = 30
SEARCH_FIELDS = ["name", "email", "phone", "address", "notes"]
MONTH_CHOICES = [
    (1, "Januar"),
    (2, "Februar"),
    (3, "März"),
    (4, "April"),
    (5, "Mai"),
    (6, "Juni"),
    (7, "Juli"),
    (8, "August"),
    (9, "September"),
    (10, "Oktober"),
    (11, "November"),
    (12, "Dezember"),
]
# Stands in for an unknown birth year: a leap year, so 29 February stays a valid date.
LEAP_YEAR = 2000


def clean_birthday(day, month, year):
    """Raises ValidationError unless day/month (both or neither) and the optional year form a date
    that isn't in the future."""
    if day is None and month is None:
        if year is not None:
            raise ValidationError("Zum Geburtsjahr fehlen Tag und Monat.")
        return
    if day is None or month is None:
        raise ValidationError("Für den Geburtstag braucht es Tag und Monat.")
    try:
        birthday = date(year or LEAP_YEAR, month, day)
    except ValueError:
        raise ValidationError("Diesen Tag gibt es nicht.") from None
    if year is not None and (year < 1900 or birthday > date.today()):
        raise ValidationError("Das Geburtsjahr liegt nicht zwischen 1900 und heute.")


def has_birthday(contact):
    return bool(contact.birth_day and contact.birth_month)


def birthday_in(contact, year):
    """The day the birthday is celebrated in `year`."""
    if contact.birth_month == 2 and contact.birth_day == 29 and not calendar.isleap(year):
        return date(year, 2, 28)
    return date(year, contact.birth_month, contact.birth_day)


def next_birthday(contact, today):
    """The next birthday on or after `today`; None without a birthday."""
    if not has_birthday(contact):
        return None
    upcoming = birthday_in(contact, today.year)
    return upcoming if upcoming >= today else birthday_in(contact, today.year + 1)


def age_on(contact, day):
    """The age the contact turns on the birthday in `day`'s year; None without a birth year."""
    return day.year - contact.birth_year if contact.birth_year else None


def days_label(days):
    return "heute" if days == 0 else ("morgen" if days == 1 else f"in {days} Tagen")


def birthday_label(contact, user):
    """ "15.03.1990" or, without a year, "15.03." in the user's date format."""
    if not has_birthday(contact):
        return ""
    if contact.birth_year:
        return format_user_date(date(contact.birth_year, contact.birth_month, contact.birth_day), user)
    return format_user_date(date(LEAP_YEAR, contact.birth_month, contact.birth_day), user, include_year=False)


def upcoming_birthdays(contacts, today, days=UPCOMING_DAYS):
    """Contacts whose birthday is within `days` from today, soonest first."""
    items = []
    for contact in contacts:
        upcoming = next_birthday(contact, today)
        if upcoming is not None and (upcoming - today).days <= days:
            items.append(
                {
                    "contact": contact,
                    "date": upcoming,
                    "days": (upcoming - today).days,
                    "days_label": days_label((upcoming - today).days),
                    "age": age_on(contact, upcoming),
                }
            )
    items.sort(key=lambda item: (item["date"], item["contact"].name.lower()))
    return items


def birthdays_between(user, first_day, last_day):
    """{day: [(contact, age)]} for every birthday from first_day to last_day, for the calendar."""
    by_day = {}
    contacts = Contact.objects.filter(owner=user, birth_day__isnull=False, birth_month__isnull=False)
    for contact in contacts:
        for year in range(first_day.year, last_day.year + 1):
            day = birthday_in(contact, year)
            if first_day <= day <= last_day:
                by_day.setdefault(day, []).append((contact, age_on(contact, day)))
    return by_day


def contacts_overview(user, today, query=""):
    """The page's contacts (filtered by `query` with the search syntax) with their open loans, the next
    birthdays and the total."""
    own = Contact.objects.filter(owner=user)
    shown = filter_by_query(own, query, SEARCH_FIELDS) if query else own
    loans = open_loans_by_person(user, today)
    items = []
    for contact in shown.order_by("name", "id"):
        upcoming = next_birthday(contact, today)
        items.append(
            {
                "contact": contact,
                "birthday": birthday_label(contact, user),
                "next_label": days_label((upcoming - today).days) if upcoming else "",
                "next_age": age_on(contact, upcoming) if upcoming else None,
                "loans": loans.get(person_key(contact.name), []),
            }
        )
    upcoming = [
        {**item, "date_label": format_user_date(item["date"], user, include_year=False)}
        for item in upcoming_birthdays(own, today)
    ]
    return {"items": items, "upcoming": upcoming, "contact_total": own.count()}


# ---- vCard ---------------------------------------------------------------------------------------


def _vcard_unescape(value):
    result, index = [], 0
    while index < len(value):
        char = value[index]
        if char == "\\" and index + 1 < len(value):
            following = value[index + 1]
            result.append("\n" if following in "nN" else following)
            index += 2
            continue
        result.append(char)
        index += 1
    return "".join(result)


def _vcard_split(value, separator):
    """Split on `separator` unless it is escaped with a backslash."""
    parts, current, index = [], [], 0
    while index < len(value):
        char = value[index]
        if char == "\\" and index + 1 < len(value):
            current.append(value[index : index + 2])
            index += 2
            continue
        if char == separator:
            parts.append("".join(current))
            current = []
        else:
            current.append(char)
        index += 1
    parts.append("".join(current))
    return parts


def _parse_bday(value):
    """(day, month, year) from "19900315", "1990-03-15", "--0315" or "--03-15"; None otherwise."""
    digits = value.strip().split("T")[0].replace("-", "")
    if value.strip().startswith("--") and len(digits) == 4 and digits.isdigit():
        return int(digits[2:]), int(digits[:2]), None
    if len(digits) == 8 and digits.isdigit():
        return int(digits[6:]), int(digits[4:6]), int(digits[:4])
    return None


def parse_vcards(text):
    """Every vCard in `text` as a dict of Contact fields (values not yet validated)."""
    # Unfold: a line starting with a space or tab continues the previous one.
    lines = []
    for raw in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        if raw[:1] in (" ", "\t") and lines:
            lines[-1] += raw[1:]
        else:
            lines.append(raw)
    cards, card = [], None
    for line in lines:
        name_part, colon, value = line.partition(":")
        if not colon:
            continue
        name, *params = name_part.split(";")
        name = name.split(".")[-1].upper()  # "item1.EMAIL" → "EMAIL"
        if name == "BEGIN" and value.strip().upper() == "VCARD":
            card = {}
        elif name == "END" and value.strip().upper() == "VCARD":
            if card is not None:
                cards.append(card)
            card = None
        elif card is None:
            continue
        elif name == "FN":
            card["name"] = _vcard_unescape(value).strip()
        elif name == "N" and "n" not in card:
            family, given, *_rest = [*_vcard_split(value, ";"), "", ""]
            card["n"] = " ".join(part for part in (_vcard_unescape(given), _vcard_unescape(family)) if part)
        elif name == "EMAIL" and "email" not in card:
            card["email"] = _vcard_unescape(value).strip()
        elif name == "TEL" and "phone" not in card:
            card["phone"] = _vcard_unescape(value).strip().removeprefix("tel:")
        elif name == "ADR" and "address" not in card:
            # PO box; extended; street; locality; region; postal code; country
            parts = [_vcard_unescape(part).strip() for part in [*_vcard_split(value, ";"), *[""] * 7][:7]]
            city = " ".join(part for part in (parts[5], parts[3]) if part)
            card["address"] = "\n".join(
                part for part in (parts[2], parts[1], city, parts[4], parts[6]) if part
            )
        elif name == "BDAY" and "birthday" not in card:
            card["birthday"] = _parse_bday(value)
        elif name == "NOTE" and "notes" not in card:
            card["notes"] = _vcard_unescape(value).strip()
    return cards


def _limited(value, field_name):
    return (value or "")[: Contact._meta.get_field(field_name).max_length]


def import_vcard_file(user, uploaded):
    """Adds the contacts of an uploaded .vcf file whose name `user` doesn't have yet, up to
    MAX_CONTACTS. Returns (imported, skipped) or raises ValidationError."""
    if uploaded.size > MAX_IMPORT_BYTES:
        raise ValidationError("Die Datei ist zu groß (höchstens 2 MB).")
    raw = uploaded.read()
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = raw.decode("latin-1")
    cards = parse_vcards(text)
    if not cards:
        raise ValidationError("Die Datei enthält keine Kontakte. Exportiere sie als vCard (.vcf).")

    own = Contact.objects.filter(owner=user)
    known = {name.casefold() for name in own.values_list("name", flat=True)}
    room = MAX_CONTACTS - own.count()
    new, skipped = [], 0
    for card in cards:
        name = _limited(card.get("name") or card.get("n"), "name").strip()
        if not name or name.casefold() in known or len(new) >= room:
            skipped += 1
            continue
        known.add(name.casefold())
        email = _limited(card.get("email"), "email")
        try:
            validate_email(email)
        except ValidationError:
            email = ""
        day = month = year = None
        if card.get("birthday"):
            day, month, year = card["birthday"]
            try:
                clean_birthday(day, month, year)
            except ValidationError:
                day = month = year = None
        new.append(
            Contact(
                owner=user,
                name=name,
                email=email,
                phone=_limited(card.get("phone"), "phone"),
                address=_limited(card.get("address"), "address"),
                birth_day=day,
                birth_month=month,
                birth_year=year,
                notes=_limited(card.get("notes"), "notes"),
            )
        )
    Contact.objects.bulk_create(new)
    return len(new), skipped


def export_vcard_file(contacts):
    """All `contacts` as one vCard 3.0 file (CRLF line endings, folded lines)."""
    lines = []
    for contact in contacts:
        given, _space, family = contact.name.rpartition(" ")
        if not given:
            given, family = family, ""
        lines += [
            "BEGIN:VCARD",
            "VERSION:3.0",
            f"FN:{_ics_escape(contact.name)}",
            f"N:{_ics_escape(family)};{_ics_escape(given)};;;",
        ]
        if contact.email:
            lines.append(f"EMAIL;TYPE=INTERNET:{_ics_escape(contact.email)}")
        if contact.phone:
            lines.append(f"TEL:{_ics_escape(contact.phone)}")
        if contact.address:
            lines.append(f"ADR:;;{_ics_escape(contact.address)};;;;")
        if has_birthday(contact):
            if contact.birth_year:
                lines.append(
                    f"BDAY:{contact.birth_year:04d}-{contact.birth_month:02d}-{contact.birth_day:02d}"
                )
            else:
                lines.append(f"BDAY:--{contact.birth_month:02d}{contact.birth_day:02d}")
        if contact.notes:
            lines.append(f"NOTE:{_ics_escape(contact.notes)}")
        lines += [f"UID:lunora-contact-{contact.pk}", "END:VCARD"]
    return "".join(f"{_ics_fold(line)}\r\n" for line in lines)
