"""The MCP endpoint for AI assistants and its OAuth metadata; logic in app/services/assistant_access.py."""

import json

from django.conf import settings
from django.http import Http404, HttpResponse, JsonResponse
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_exempt

from app.services import assistant_access, assistant_clients
from app.services.system_settings import disabled_feature_response, feature_enabled
from app.services.throttle import count_hit

# Room for one picture as base64 (ticket_attachment_add: 8 MB become about 10.7 MB).
MAX_BODY_BYTES = 12 * 1024 * 1024


def _metadata_url(request):
    return request.build_absolute_uri(reverse("assistant_oauth_resource"))


def _refusal(request, status, message):
    response = JsonResponse({"error": message}, status=status)
    if status == 401:
        # RFC 9728: tells the assistant where to find the authorization server.
        response["WWW-Authenticate"] = (
            f'Bearer error="invalid_token", resource_metadata="{_metadata_url(request)}"'
        )
    return response


@csrf_exempt  # bearer-token API: no cookies, so no CSRF to guard against
@never_cache
def assistant_mcp(request):
    if not assistant_access.is_configured():
        raise Http404
    if not feature_enabled("assistant_access"):
        return disabled_feature_response(request, "assistant_access", json_response=True)
    if request.method != "POST":
        # No server-sent event stream: GET answers 405, as the Streamable HTTP transport allows.
        response = HttpResponse(status=405)
        response["Allow"] = "POST"
        return response
    scheme, _space, token = request.headers.get("Authorization", "").partition(" ")
    if scheme.lower() != "bearer" or not token:
        response = _refusal(request, 401, "Anmeldung erforderlich.")
        response["WWW-Authenticate"] = (
            f'Bearer resource_metadata="{_metadata_url(request)}", scope="{" ".join(assistant_access.SCOPES)}"'
        )
        return response
    try:
        user, client_id = assistant_access.access_for_token(token.strip())
    except assistant_access.AccessError as error:
        return _refusal(request, error.status, error.message)
    if assistant_clients.touch_client(user, client_id).revoked_at is not None:
        return _refusal(
            request,
            403,
            "Du hast diesen Assistenten in Lunora getrennt. Unter Einstellungen → Sicherheit → "
            "KI-Assistenten lässt er sich wieder zulassen.",
        )
    if count_hit(f"assistant-mcp:{user.pk}", 60) > assistant_access.CALLS_PER_MINUTE:
        response = JsonResponse({"error": "Zu viele Anfragen, bitte kurz warten."}, status=429)
        response["Retry-After"] = "60"
        return response
    # Read from the stream: request.body stops at DATA_UPLOAD_MAX_MEMORY_SIZE (2.5 MB), below a picture.
    body = request.read(MAX_BODY_BYTES + 1)
    if len(body) > MAX_BODY_BYTES:
        return JsonResponse({"error": "Anfrage zu groß."}, status=413)
    try:
        message = json.loads(body)
    except ValueError:
        return JsonResponse(assistant_access.parse_error(), status=400)
    answer = assistant_access.handle_message(user, message, client_id=client_id, request=request)
    if answer is None:
        return HttpResponse(status=202)
    return JsonResponse(answer)


def assistant_oauth_resource(request):
    """OAuth 2.0 Protected Resource Metadata (RFC 9728) for /mcp: Keycloak signs the assistants in."""
    if not assistant_access.is_configured():
        raise Http404
    return JsonResponse(
        {
            "resource": request.build_absolute_uri(reverse("assistant_mcp")),
            "authorization_servers": [settings.OIDC_ISSUER],
            "scopes_supported": list(assistant_access.SCOPES),
            "bearer_methods_supported": ["header"],
            "resource_name": "Lunora",
        }
    )
