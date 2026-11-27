"""Domain exceptions for Dockit."""

from __future__ import annotations


class DockitError(Exception):
    """User-facing operational or validation error."""

    def __init__(self, message: str, *, exit_code: int = 1) -> None:
        super().__init__(message)
        self.exit_code = exit_code


class SelectionCancelledError(DockitError):
    """Raised when interactive selection is cancelled by the user."""

    def __init__(
        self,
        message: str = "Selection cancelled.",
        *,
        exit_code: int = 130,
    ) -> None:
        super().__init__(message, exit_code=exit_code)
