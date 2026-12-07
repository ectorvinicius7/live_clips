class PermanentServiceError(RuntimeError):
    pass


class ConfigurationError(PermanentServiceError):
    pass


class TemporaryServiceError(RuntimeError):
    pass
