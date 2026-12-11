"""Browser UI — a single template that drives the existing DRF API with
vanilla JS (same-origin fetch calls, no build step, no extra framework).
Kept separate from views.py: that file is the API surface, this is a
different delivery mechanism for the same services/models.
"""
from django.views.generic import TemplateView


class BatchUIView(TemplateView):
    template_name = "batches/index.html"
