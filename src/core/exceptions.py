class AppError(Exception):
    def __init__(self, message: str, *, status_code: int = 500):
        super().__init__(message)
        self.message = message
        self.status_code = status_code


class ConfigurationError(AppError):
    def __init__(self, message: str):
        super().__init__(message, status_code=500)


class InfrastructureError(AppError):
    def __init__(self, message: str):
        super().__init__(message, status_code=503)


class DataIntegrityError(AppError):
    def __init__(self, message: str):
        super().__init__(message, status_code=500)


class UncoveredSfsDate(AppError):
    def __init__(self, snapshot: str | None, guidance: str = ""):
        detail = f" The indexed snapshot is dated {snapshot}." if snapshot else ""
        hint = f" {guidance}" if guidance else ""
        super().__init__(f"The requested legal period is outside the available date coverage.{detail}{hint}", status_code=422)


class SfsReferenceNotFound(AppError):
    def __init__(self, references: list[str]):
        super().__init__(f"The indexed snapshot does not contain: {', '.join(references)}.", status_code=404)


class SfsReferenceLimit(AppError):
    def __init__(self, limit: int):
        super().__init__(f"Compare at most {limit} exact provisions in one question.", status_code=422)

