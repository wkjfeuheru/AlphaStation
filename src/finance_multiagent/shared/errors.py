class DomainError(Exception):
    def __init__(self, code, message, details=None, retryable=False):
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details
        self.retryable = retryable


def require(condition, code, message, details=None):
    if not condition:
        raise DomainError(code, message, details)
