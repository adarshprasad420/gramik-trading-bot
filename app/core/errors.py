"""Errors the chat can turn into a short reply."""


class GramikError(Exception):
    """Base error for expected business failures."""


class InsufficientStockError(GramikError):
    """A deal asked for more stock than the listing currently has."""


class CatalogueError(GramikError):
    """The extracted product is not in the seeded catalogue."""


class PriceChangedError(GramikError):
    """The seller changed the rate after the buyer was shown the offer."""
