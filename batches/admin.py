from django.contrib import admin

from batches.models import Batch, Document, Finding


@admin.register(Batch)
class BatchAdmin(admin.ModelAdmin):
    list_display = ("id", "status", "zip_filename", "total_documents", "created_at")
    list_filter = ("status",)
    readonly_fields = [f.name for f in Batch._meta.fields]


@admin.register(Document)
class DocumentAdmin(admin.ModelAdmin):
    list_display = ("id", "batch", "original_filename", "status", "attempt_count", "created_at")
    list_filter = ("status",)
    search_fields = ("original_filename",)
    readonly_fields = [f.name for f in Document._meta.fields]


@admin.register(Finding)
class FindingAdmin(admin.ModelAdmin):
    list_display = ("id", "document", "variable_name", "extraction_status", "review_status")
    list_filter = ("extraction_status", "review_status")
    readonly_fields = [f.name for f in Finding._meta.fields]
