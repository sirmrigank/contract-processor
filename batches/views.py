import logging

from django.db.models import Prefetch
from django.http import HttpResponse
from django.shortcuts import get_object_or_404
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import generics, status
from rest_framework.response import Response
from rest_framework.views import APIView

from batches.exceptions import ZipValidationError
from batches.models import Batch, Document, Finding
from batches.serializers import (
    BatchCreateSerializer,
    BatchSerializer,
    BatchSummarySerializer,
    DocumentDetailSerializer,
    DocumentSerializer,
    FindingReviewActionSerializer,
    FindingSerializer,
)
from batches.services import batch_service, review_service
from batches.services.sample_data_service import build_sample_zip_bytes

logger = logging.getLogger(__name__)


class BatchListCreateView(generics.ListCreateAPIView):
    """
    GET: paginated list of batches with per-status document counts.
    POST: upload a ZIP (multipart) + `variables` to start a new batch.
    """

    def get_queryset(self):
        return batch_service.list_batches()

    def get_serializer_class(self):
        return BatchCreateSerializer if self.request.method == "POST" else BatchSerializer

    @extend_schema(request=BatchCreateSerializer, responses={201: BatchSerializer})
    def post(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        try:
            batch = batch_service.create_batch_from_upload(
                zip_file=serializer.validated_data["zip_file"],
                raw_variables=serializer.validated_data["variables"],
                zip_filename=serializer.validated_data["zip_file"].name,
                created_by=request.headers.get("X-User", ""),
            )
        except ZipValidationError:
            raise  # handled by batches.exceptions.api_exception_handler -> 400

        batch = batch_service.annotate_document_counts(Batch.objects.filter(id=batch.id)).get()
        return Response(BatchSerializer(batch).data, status=status.HTTP_201_CREATED)


class BatchDetailView(generics.RetrieveAPIView):
    serializer_class = BatchSerializer
    lookup_url_kwarg = "batch_id"

    def get_queryset(self):
        return batch_service.annotate_document_counts(Batch.objects.all())


class BatchDocumentListView(generics.ListAPIView):
    serializer_class = DocumentSerializer

    def get_queryset(self):
        batch = get_object_or_404(Batch, id=self.kwargs["batch_id"])
        return Document.objects.filter(batch=batch).order_by("sequence")


class DocumentDetailView(generics.RetrieveAPIView):
    serializer_class = DocumentDetailSerializer
    lookup_url_kwarg = "document_id"

    def get_queryset(self):
        # Avoid N+1: one query for the document, one for its findings
        # (prefetch), instead of a query-per-finding-access.
        return Document.objects.prefetch_related(
            Prefetch("findings", queryset=Finding.objects.order_by("variable_name"))
        )


class FindingReviewView(APIView):
    @extend_schema(request=FindingReviewActionSerializer, responses={200: FindingSerializer})
    def post(self, request, finding_id):
        serializer = FindingReviewActionSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        finding = review_service.review_finding(
            finding_id=finding_id,
            action=serializer.validated_data["action"],
            reviewed_by=serializer.validated_data["reviewed_by"],
        )
        return Response(FindingSerializer(finding).data, status=status.HTTP_200_OK)


class BatchSummaryView(APIView):
    @extend_schema(responses={200: BatchSummarySerializer})
    def get(self, request, batch_id):
        batch = get_object_or_404(
            batch_service.annotate_document_counts(Batch.objects.all()), id=batch_id
        )
        finding_counts = batch_service.get_finding_status_counts(batch)

        payload = {
            "id": batch.id,
            "status": batch.status,
            "total_documents": batch.total_documents,
            "pending_documents": batch.pending_documents,
            "processing_documents": batch.processing_documents,
            "completed_documents": batch.completed_documents,
            "failed_documents": batch.failed_documents,
            "total_findings": finding_counts["total"],
            "accepted_findings": finding_counts[Finding.ReviewStatus.ACCEPTED],
            "rejected_findings": finding_counts[Finding.ReviewStatus.REJECTED],
            "pending_review_findings": finding_counts[Finding.ReviewStatus.PENDING],
        }
        return Response(BatchSummarySerializer(payload).data)


class SampleZipDownloadView(APIView):
    """Generates a small ZIP of fake rent-agreement documents on the fly,
    so the web UI (and anyone without a terminal) has something to upload
    without needing the generate_sample_zip management command.
    """

    @extend_schema(
        parameters=[
            OpenApiParameter(
                name="count", type=int, required=False, description="Number of documents, max 50 (default 5)."
            )
        ],
        responses={200: {"type": "string", "format": "binary"}},
    )
    def get(self, request):
        try:
            count = int(request.query_params.get("count", 5))
        except ValueError:
            count = 5

        zip_bytes = build_sample_zip_bytes(count)
        response = HttpResponse(zip_bytes, content_type="application/zip")
        response["Content-Disposition"] = 'attachment; filename="sample_batch.zip"'
        response["Content-Length"] = str(len(zip_bytes))
        return response
