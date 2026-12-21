"""Engine exceptions. Each carries a message that tells the operator what to do."""


class EclError(Exception):
    """Base class for all engine errors."""


class ConfigError(EclError):
    """A configuration file is missing, malformed or inconsistent."""


class DataContractError(EclError):
    """Input data does not meet its contract (missing columns, wrong types)."""


class DataQualityError(EclError):
    """Blocking data-quality exceptions were found and not signed off."""


class ModelError(EclError):
    """A model could not be estimated or produced an invalid result."""


class ReproducibilityError(EclError):
    """A run cannot be made reproducible (e.g. dirty git tree) or failed verification."""
