from __future__ import annotations


class CartLockedError(Exception):
    """Raised when a cart can no longer be mutated after approval."""


class InsufficientStockError(Exception):
    """Raised when stock is insufficient for approval in cancel mode."""

    def __init__(self, shortages: list[dict], message: str = "Insufficient stock") -> None:
        super().__init__(message)
        self.shortages = shortages


class InProgressStockTxError(Exception):
    """Raised when inventory transaction is currently in progress."""


class FailedStockTxError(Exception):
    """Raised when previous inventory transaction failed for same mode."""


class CartRequirementsValidationError(Exception):
    """Raised when cart requirement rows violate business validation rules."""

    def __init__(self, code: str, message: str, invalid_rows: list[dict] | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.invalid_rows = invalid_rows or []


class PriceSyncRequiredError(Exception):
    """Raised when a draft cart's prices must be explicitly synchronized before approval."""
