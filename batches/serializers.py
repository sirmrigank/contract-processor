from rest_framework import serializers

from batches.models import Batch, Document, Finding


class BatchCreateSerializer(serializers.Serializer):
    zip_file = serializers.FileField(write_only=True)
    variables = serializers.JSONField(
        binary=True,  # accept either a native JSON array or a JSON-encoded string (multipart form field)
        help_text='List of variable names to extract, e.g. ["effective_date", "monthly_rent"]',
    )

    def validate_zip_file(self, value):
        if not value.name.lower().endswith(".zip"):
            raise serializers.ValidationError("Upload must be a .zip file.")
        return value


class FindingSerializer(serializers.ModelSerializer):
    class Meta:
        model = Finding
        fields = [
            "id",
            "variable_name",
            "extracted_value",
            "extraction_status",
            "review_status",
            "reviewed_by",
            "reviewed_at",
            "created_at",
            "updated_at",
        ]
        read_only_fields = fields


class FindingReviewActionSerializer(serializers.Serializer):
    ACTION_CHOICES = ("accept", "reject")

    action = serializers.ChoiceField(choices=ACTION_CHOICES)
    reviewed_by = serializers.CharField(required=False, allow_blank=True, default="")


class DocumentSerializer(serializers.ModelSerializer):
    class Meta:
        model = Document
        fields = [
            "id",
            "batch",
            "sequence",
            "original_filename",
            "status",
            "size_bytes",
            "attempt_count",
            "error_message",
            "created_at",
            "updated_at",
        ]
        read_only_fields = fields


class DocumentDetailSerializer(DocumentSerializer):
    findings = FindingSerializer(many=True, read_only=True)

    class Meta(DocumentSerializer.Meta):
        fields = DocumentSerializer.Meta.fields + ["findings"]


class _DocumentCountsMixin(serializers.Serializer):
    """Reads the conditional-aggregation annotations added by
    ``batch_service.annotate_document_counts`` — see that function for why
    this is computed via GROUP BY rather than a stored counter column.
    """

    pending_documents = serializers.IntegerField(read_only=True)
    processing_documents = serializers.IntegerField(read_only=True)
    completed_documents = serializers.IntegerField(read_only=True)
    failed_documents = serializers.IntegerField(read_only=True)


class BatchSerializer(_DocumentCountsMixin, serializers.ModelSerializer):
    class Meta:
        model = Batch
        fields = [
            "id",
            "status",
            "zip_filename",
            "variables",
            "total_documents",
            "pending_documents",
            "processing_documents",
            "completed_documents",
            "failed_documents",
            "created_by",
            "error_message",
            "created_at",
            "updated_at",
        ]
        read_only_fields = fields


class BatchSummarySerializer(serializers.Serializer):
    batch_id = serializers.UUIDField(source="id")
    status = serializers.CharField()
    total_documents = serializers.IntegerField()
    pending_documents = serializers.IntegerField()
    processing_documents = serializers.IntegerField()
    completed_documents = serializers.IntegerField()
    failed_documents = serializers.IntegerField()
    total_findings = serializers.IntegerField()
    accepted_findings = serializers.IntegerField()
    rejected_findings = serializers.IntegerField()
    pending_review_findings = serializers.IntegerField()
