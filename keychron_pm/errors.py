"""Typed errors for the Keychron PM service."""


class PmError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status
        self.message = message
