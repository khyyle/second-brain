"""Public error messages and expected pipeline failures."""

CRASH_REASON = "An unexpected error occurred. For details, see the backend logs."


class SecondBrainError(Exception):
    """An expected failure with a reason safe to show to the user.

    Examples include an unreadable input file, unavailable local inference
    or an exhausted provider account.

    Parameters
    ----------
    reason: str
        A short explanation of what went wrong, without private diagnostics.
    """

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason
