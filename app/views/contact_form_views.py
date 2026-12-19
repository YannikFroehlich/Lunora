import logging
from smtplib import SMTPException

from django.conf import settings
from django.core.mail import EmailMessage
from django.shortcuts import render
from django.views.decorators.http import require_http_methods

from app.forms import PublicContactForm
from app.services.audit_log import client_ip
from app.services.throttle import count_hit
from app.services.turnstile import verify_turnstile_token

logger = logging.getLogger(__name__)

CONTACT_EMAIL = "kontakt@yfserver.de"
MESSAGES_PER_HOUR = 5  # per address
MESSAGES_PER_HOUR_TOTAL = 30  # protects the mailbox from a botnet


@require_http_methods(["GET", "POST"])
def contact_form(request):
    """The second way to reach the operator next to e-mail (section 5 DDG). Nothing is stored here,
    the message only goes to the mailbox."""
    form = PublicContactForm(request.POST or None)
    status = 200
    if request.method == "POST" and form.is_valid():
        if not verify_turnstile_token(request.POST.get("cf-turnstile-response"), "contact"):
            form.add_error(None, "Die Sicherheitsprüfung ist fehlgeschlagen. Bitte versuche es erneut.")
        elif (
            count_hit(f"contact-form:{client_ip(request)}", 3600) > MESSAGES_PER_HOUR
            or count_hit("contact-form", 3600) > MESSAGES_PER_HOUR_TOTAL
        ):
            status = 429
            form.add_error(None, f"Zu viele Nachrichten. Bitte schreib eine E-Mail an {CONTACT_EMAIL}.")
        else:
            data = form.cleaned_data
            try:
                EmailMessage(
                    "Kontaktformular yfserver.de",
                    f"Name: {data['name']}\nE-Mail: {data['email']}\n\n{data['message']}",
                    settings.DEFAULT_FROM_EMAIL,
                    [CONTACT_EMAIL],
                    reply_to=[data["email"]],
                ).send()
                return render(request, "app/contact_form.html", {"sent": True})
            except (SMTPException, OSError):
                logger.exception("Contact form message could not be sent.")
                status = 502
                form.add_error(
                    None, f"Senden hat nicht geklappt. Bitte schreib eine E-Mail an {CONTACT_EMAIL}."
                )
    return render(
        request,
        "app/contact_form.html",
        {
            "form": form,
            "turnstile_site_key": (
                settings.CLOUDFLARE_TURNSTILE_SITE_KEY if settings.CLOUDFLARE_TURNSTILE_REQUIRED else ""
            ),
        },
        status=status,
    )
