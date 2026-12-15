import json
import logging

from django.core.exceptions import RequestDataTooBig
from django.http import JsonResponse
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from app.models import ProjectRepository
from app.services.github_integration import handle_delivery, signature_valid
from app.services.system_settings import disabled_feature_response, feature_enabled
from app.services.throttle import count_hit

logger = logging.getLogger(__name__)

# Deliveries per repository and minute; a busy push day stays far below.
WEBHOOK_LIMIT = 120


@csrf_exempt
@never_cache
@require_POST
def github_webhook(request, webhook_id):
    """GitHub's webhook for a project's linked repository (LUNORA-102). No login: the delivery must
    carry the repository's HMAC signature, checked before the payload is read."""
    if not feature_enabled("tasks"):
        return disabled_feature_response(request, "tasks", json_response=True)
    repository = (
        ProjectRepository.objects.select_related("project__owner").filter(webhook_id=webhook_id).first()
    )
    if repository is None:
        return JsonResponse({"error": "not_found"}, status=404)
    if count_hit(f"github-webhook:{repository.pk}", 60) > WEBHOOK_LIMIT:
        return JsonResponse({"error": "too_many_requests"}, status=429)
    try:
        body = request.body
    except RequestDataTooBig:
        return JsonResponse({"error": "too_large"}, status=413)
    if not signature_valid(repository.webhook_secret, body, request.headers.get("X-Hub-Signature-256", "")):
        return JsonResponse({"error": "signature"}, status=401)
    try:
        payload = json.loads(body or b"{}")
    except ValueError:
        return JsonResponse({"error": "invalid_json"}, status=400)
    event = request.headers.get("X-GitHub-Event", "")
    try:
        result = handle_delivery(repository, event, payload)
    except Exception:
        # Logged without the payload: commit messages and names are the owner's data.
        logger.exception("GitHub webhook delivery for project %s failed", repository.project_id)
        return JsonResponse({"error": "failed"}, status=500)
    return JsonResponse(result)
