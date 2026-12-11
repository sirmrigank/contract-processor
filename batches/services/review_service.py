"""Human review of findings — accept/reject, safe under concurrent requests."""
from django.db import transaction
from django.utils import timezone

from batches.exceptions import ConcurrentReviewConflict, ResourceNotFound
from batches.models import Finding

_ACTION_TO_STATUS = {
    "accept": Finding.ReviewStatus.ACCEPTED,
    "reject": Finding.ReviewStatus.REJECTED,
}


def review_finding(*, finding_id, action: str, reviewed_by: str = "") -> Finding:
    target_status = _ACTION_TO_STATUS[action]  # validated by the serializer before this is called

    with transaction.atomic():
        try:
            # select_for_update() serializes concurrent reviewers racing on
            # the same finding: the second request blocks until the first
            # commits, then re-reads the now-updated row rather than acting
            # on a stale in-memory copy.
            finding = Finding.objects.select_for_update().get(id=finding_id)
        except Finding.DoesNotExist as exc:
            raise ResourceNotFound(f"Finding {finding_id} not found.") from exc

        if finding.review_status == target_status:
            # Idempotent re-application of the same decision (e.g. a client
            # retrying a timed-out request) is a no-op success, not an error.
            return finding

        if finding.review_status != Finding.ReviewStatus.PENDING:
            raise ConcurrentReviewConflict(
                f"Finding {finding_id} was already {finding.review_status} by another reviewer."
            )

        finding.review_status = target_status
        finding.reviewed_by = reviewed_by
        finding.reviewed_at = timezone.now()
        finding.save(update_fields=["review_status", "reviewed_by", "reviewed_at", "updated_at"])
        return finding
