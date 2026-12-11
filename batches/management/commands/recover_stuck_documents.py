from django.core.management.base import BaseCommand

from batches.services.recovery_service import recover_stuck_documents


class Command(BaseCommand):
    help = (
        "Manually run the stuck-document recovery sweep "
        "(normally run automatically every minute by Celery Beat)."
    )

    def handle(self, *args, **options):
        result = recover_stuck_documents()
        self.stdout.write(self.style.SUCCESS(f"Recovery sweep complete: {result}"))
