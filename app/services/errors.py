"""Shared upstream exception types.

Kept in its own module so the breaker layer, the live clients and the
ingestion services can all refer to the same class without import cycles.
"""

from __future__ import annotations


class UpstreamUnavailable(RuntimeError):
    """An authority could not be reached, rate-limited us, or sent garbage."""
