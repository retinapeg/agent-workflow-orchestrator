class ArenaError(Exception):
    """Base error shown to CLI users without a traceback by default."""


class ProviderError(ArenaError):
    """A model's reply could not be used as what was asked for."""
