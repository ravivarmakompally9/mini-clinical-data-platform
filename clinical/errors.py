"""Problems the user can fix. Their messages are safe to show: they never contain patient data or keys."""


class ClinicalError(ValueError):
    """Base class. The command line prints the message and exits with code 1."""


class BadInputFolder(ClinicalError):
    """The data folder is missing something or cannot be read."""


class BadKeyFile(ClinicalError):
    """The secret key exists but is damaged."""


class NoDataset(ClinicalError):
    """The clean dataset has not been built, or the file is something else."""


class InvalidQuestion(ClinicalError):
    """The filters of a question are unknown, impossible or of the wrong type."""


class PrivacyLeak(ClinicalError):
    """The final check found a raw identifier, so nothing was written."""
