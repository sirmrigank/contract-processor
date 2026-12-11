from django.contrib import admin
from django.urls import include, path
from drf_spectacular.views import SpectacularAPIView, SpectacularSwaggerView

from batches.ui_views import BatchUIView

urlpatterns = [
    path("", BatchUIView.as_view(), name="ui-home"),
    path("admin/", admin.site.urls),
    path("api/", include("batches.urls")),
    path("api/schema/", SpectacularAPIView.as_view(), name="schema"),
    path(
        "api/docs/",
        SpectacularSwaggerView.as_view(url_name="schema"),
        name="swagger-ui",
    ),
]
