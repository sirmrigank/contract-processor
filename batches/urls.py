from django.urls import path

from batches import views

urlpatterns = [
    path("batches/", views.BatchListCreateView.as_view(), name="batch-list-create"),
    path("batches/<uuid:batch_id>/", views.BatchDetailView.as_view(), name="batch-detail"),
    path(
        "batches/<uuid:batch_id>/documents/",
        views.BatchDocumentListView.as_view(),
        name="batch-document-list",
    ),
    path("batches/<uuid:batch_id>/summary/", views.BatchSummaryView.as_view(), name="batch-summary"),
    path("documents/<uuid:document_id>/", views.DocumentDetailView.as_view(), name="document-detail"),
    path("findings/<uuid:finding_id>/review/", views.FindingReviewView.as_view(), name="finding-review"),
    path("sample-zip/", views.SampleZipDownloadView.as_view(), name="sample-zip-download"),
]
