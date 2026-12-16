"""Checks that a running Macrostrat environment answers as its clients expect."""

from .catalog import CATALOG
from .model import (
    Check,
    Compressed,
    Contains,
    ContentType,
    Expectation,
    JSONPath,
    MaxElapsed,
    Near,
    NonEmpty,
    Redirect,
    Result,
    Status,
)
from .runner import run_checks
