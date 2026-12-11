import random
import time

from django.conf import settings

from .base import ExtractedVariable, ExtractionService
from .exceptions import PermanentExtractionError, TransientExtractionError

_DATE_LIKE_SUFFIXES = ("date", "_on", "period")
_MONEY_LIKE_SUFFIXES = ("rent", "deposit", "charge", "charges", "amount", "fee")


def _fake_value_for(variable_name: str, rng: random.Random) -> str:
    """Generate a plausible-looking random value based on the variable's name.

    This is purely cosmetic (the assignment only requires "randomly
    generated values"), but realistic-looking values make the API output
    easier to eyeball during a demo/interview than opaque UUIDs everywhere.
    """
    name = variable_name.lower()
    if any(name.endswith(suffix) for suffix in _DATE_LIKE_SUFFIXES):
        year = rng.randint(2022, 2027)
        month = rng.randint(1, 12)
        day = rng.randint(1, 28)
        return f"{year:04d}-{month:02d}-{day:02d}"
    if any(name.endswith(suffix) for suffix in _MONEY_LIKE_SUFFIXES):
        return str(rng.randint(5_000, 500_000))
    if "law" in name or "jurisdiction" in name:
        return rng.choice(["Delhi, India", "Maharashtra, India", "Karnataka, India", "England and Wales"])
    if "notice" in name:
        return f"{rng.choice([15, 30, 45, 60, 90])} days"
    # Generic fallback: short human-looking clause/value text.
    words = ["clause", "term", "obligation", "party", "covenant", "schedule"]
    return " ".join(rng.choice(words) for _ in range(rng.randint(3, 6))).capitalize()


class MockExtractionService(ExtractionService):
    """Deterministic-enough fake extraction provider.

    Injects configurable transient/permanent failure rates so the retry,
    backoff and dead-lettering logic in ``batches.tasks`` has something
    real to exercise in tests and in the docker-compose demo, without
    depending on an external OCR/LLM service.
    """

    def __init__(
        self,
        transient_failure_rate: float | None = None,
        permanent_failure_rate: float | None = None,
        min_latency_seconds: float | None = None,
        max_latency_seconds: float | None = None,
        seed: int | None = None,
    ) -> None:
        self._transient_failure_rate = (
            transient_failure_rate
            if transient_failure_rate is not None
            else settings.EXTRACTION_TRANSIENT_FAILURE_RATE
        )
        self._permanent_failure_rate = (
            permanent_failure_rate
            if permanent_failure_rate is not None
            else settings.EXTRACTION_PERMANENT_FAILURE_RATE
        )
        self._min_latency = (
            min_latency_seconds
            if min_latency_seconds is not None
            else settings.EXTRACTION_MIN_LATENCY_SECONDS
        )
        self._max_latency = (
            max_latency_seconds
            if max_latency_seconds is not None
            else settings.EXTRACTION_MAX_LATENCY_SECONDS
        )
        # A fresh Random instance (not the shared `random` module) so this
        # service's randomness never interferes with, or is interfered by,
        # unrelated `random.seed()` calls elsewhere (e.g. in tests).
        self._rng = random.Random(seed)

    def extract(self, *, file_bytes: bytes, filename: str, variables: list[str]) -> list[ExtractedVariable]:
        if self._max_latency > 0:
            time.sleep(self._rng.uniform(self._min_latency, self._max_latency))

        roll = self._rng.random()
        if roll < self._permanent_failure_rate:
            raise PermanentExtractionError(
                f"mock provider could not parse {filename!r} (simulated unsupported content)"
            )
        if roll < self._permanent_failure_rate + self._transient_failure_rate:
            raise TransientExtractionError(
                f"mock provider timed out extracting {filename!r} (simulated transient error)"
            )

        return [
            ExtractedVariable(variable_name=var, value=_fake_value_for(var, self._rng))
            for var in variables
        ]


def get_extraction_service() -> ExtractionService:
    """Factory mirroring ``batches.storage.get_storage_backend`` — one seam
    to swap the mock for a real provider later."""
    return MockExtractionService()
