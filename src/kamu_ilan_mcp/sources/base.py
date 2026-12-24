"""The contract every source adapter implements."""

from datetime import date
from typing import Literal, Protocol

from pydantic import BaseModel

from ..models import Job, SourceName

SourceErrorKind = Literal["blocked", "timeout", "changed", "too_large", "network"]


class SourceError(Exception):
    """A source could not be read; ``message`` is safe to log and show."""

    def __init__(self, kind: SourceErrorKind, message: str) -> None:
        super().__init__(message)
        self.kind: SourceErrorKind = kind
        self.message = message


class JobRef(BaseModel):
    """One listed announcement. Adapters may subclass it to carry listing data."""

    key: str
    title: str
    url: str
    published: date | None = None
    fingerprint: str


class Source(Protocol):
    @property
    def name(self) -> SourceName: ...

    async def list_refs(self) -> list[JobRef]:
        """Every currently listed announcement; raises SourceError."""
        ...

    async def fetch(self, ref: JobRef) -> Job:
        """Read one announcement; raises SourceError.

        The job's ``fingerprint`` must equal ``ref.fingerprint``.
        """
        ...
