class ServiceError(Exception):
    def __init__(self, status: int, code: int, message: str):
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


def missing_session():
    return ServiceError(404, 40401, '会话不存在或不属于当前客户端')
