"""Actionable scientific input failures shared by table and instrument workflows."""


class FigureInputError(ValueError):
    """The caller can act on a stable code without parsing translated text."""

    def __init__(self, code, message, field, action, **details):
        super().__init__(message)
        self.response = dict(
            ok=False,
            status="needs_input",
            error=message,
            error_code=code,
            field=field,
            next_action=action,
            retry_unchanged=False,
            **details,
        )
