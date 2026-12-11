import pytest

from batches.exceptions import ConcurrentReviewConflict, ResourceNotFound
from batches.models import Finding
from batches.services import review_service
from batches.tests.factories import create_batch_with_document

pytestmark = pytest.mark.django_db


def _finding(**overrides):
    _, document = create_batch_with_document()
    defaults = dict(document=document, variable_name="effective_date", extracted_value="2026-01-01")
    defaults.update(overrides)
    return Finding.objects.create(**defaults)


def test_accept_finding():
    finding = _finding()
    result = review_service.review_finding(finding_id=finding.id, action="accept", reviewed_by="alice")
    assert result.review_status == Finding.ReviewStatus.ACCEPTED
    assert result.reviewed_by == "alice"
    assert result.reviewed_at is not None


def test_reject_finding():
    finding = _finding()
    result = review_service.review_finding(finding_id=finding.id, action="reject", reviewed_by="bob")
    assert result.review_status == Finding.ReviewStatus.REJECTED


def test_second_reviewer_with_different_action_raises_conflict():
    finding = _finding()
    review_service.review_finding(finding_id=finding.id, action="accept", reviewed_by="alice")

    with pytest.raises(ConcurrentReviewConflict):
        review_service.review_finding(finding_id=finding.id, action="reject", reviewed_by="bob")


def test_repeating_the_same_action_is_idempotent():
    finding = _finding()
    first = review_service.review_finding(finding_id=finding.id, action="accept", reviewed_by="alice")
    second = review_service.review_finding(finding_id=finding.id, action="accept", reviewed_by="alice-retry")

    assert first.review_status == second.review_status == Finding.ReviewStatus.ACCEPTED
    # The idempotent no-op path returns the finding as it already was —
    # the second (retried) caller's identity does not overwrite the record.
    assert second.reviewed_by == "alice"


def test_reviewing_missing_finding_raises_not_found():
    import uuid

    with pytest.raises(ResourceNotFound):
        review_service.review_finding(finding_id=uuid.uuid4(), action="accept")
