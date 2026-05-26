"""Typed errors with stable codes.

Exit-code contract used by the CLI:
  0  the request was answered
  1  a negative answer about valid input (conflict, illegal transition,
     a spray withholding period still in force, insufficient stock)
  2  unusable input or environment (bad format, missing actor, missing
     database, unknown reference)
"""


class CasklyError(Exception):
    """Base error carrying a stable machine-readable code."""

    code = "caskly_error"
    exit_code = 2

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


class ValidationError(CasklyError):
    code = "validation_error"
    exit_code = 2


class NotFoundError(CasklyError):
    code = "not_found"
    exit_code = 2


class ConflictError(CasklyError):
    code = "conflict"
    exit_code = 1


class TransitionError(CasklyError):
    code = "illegal_transition"
    exit_code = 1


class WithholdingError(CasklyError):
    """Harvest attempted inside a spray withholding period."""

    code = "withholding_period"
    exit_code = 1


class EntryBlockedError(CasklyError):
    """Entry into a monitored zone refused on safety grounds."""

    code = "entry_blocked"
    exit_code = 1


class InsufficientError(CasklyError):
    """Not enough of a measured quantity (stock, volume, cases)."""

    code = "insufficient_quantity"
    exit_code = 1


def conflict_or_validation(exc: Exception, conflict_message: str) -> CasklyError:
    """Map a SQLite integrity failure to the error it actually is.

    Only a UNIQUE constraint failure means "already exists" (a
    conflict, exit 1). A CHECK or FOREIGN KEY failure is unusable
    input (exit 2) and must not be reported as a duplicate that may
    not exist, so it surfaces with SQLite's own detail instead.
    """
    if "UNIQUE constraint failed" in str(exc):
        return ConflictError(conflict_message)
    return ValidationError(f"constraint violated: {exc}")
