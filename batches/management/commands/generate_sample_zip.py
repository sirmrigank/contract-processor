"""Generates a small sample ZIP of fake contract documents for manual
testing / curl examples (README references this)."""
from pathlib import Path

from django.core.management.base import BaseCommand, CommandParser

from batches.services.sample_data_service import build_sample_zip_bytes


class Command(BaseCommand):
    help = "Generate a sample ZIP of fake rent-agreement .txt files for testing the batch-upload API."

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument("output_path", type=str, help="Where to write the ZIP, e.g. sample_data/sample_batch.zip")
        parser.add_argument("--count", type=int, default=5)

    def handle(self, *args, **options):
        output_path = Path(options["output_path"])
        output_path.parent.mkdir(parents=True, exist_ok=True)
        count = options["count"]

        output_path.write_bytes(build_sample_zip_bytes(count))

        self.stdout.write(self.style.SUCCESS(f"Wrote {count} sample documents to {output_path}"))
