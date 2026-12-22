"""ASGI 请求追踪及统一错误响应；不使用会影响流式取消的 BaseHTTPMiddleware。"""
import logging
import re
import time
from uuid import uuid4

from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException

from app.core.errors import ServiceError

logger = logging.getLogger(__name__)


class RequestMiddleware:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope['type'] != 'http':
            return await self.app(scope, receive, send)
        headers = dict(scope['headers'])
        supplied = headers.get(b'x-request-id', b'').decode('ascii', errors='ignore')
        request_id = supplied if re.fullmatch(r'[A-Za-z0-9_-]{1,128}', supplied) else 'req_' + uuid4().hex
        scope.setdefault('state', {})['request_id'] = request_id
        started = time.monotonic()
        status = 500
        received = 0

        async def read():
            nonlocal received
            message = await receive()
            if message['type'] == 'http.request':
                received += len(message.get('body', b''))
                if received > 65536:
                    raise ServiceError(413, 40001, '请求体超过 64KB')
            return message

        async def write(message):
            nonlocal status
            if message['type'] == 'http.response.start':
                status = message['status']
                response_headers = [(key, value) for key, value in message.get('headers', [])
                                    if key.lower() != b'x-request-id']
                message['headers'] = response_headers + [(b'x-request-id', request_id.encode('ascii'))]
                if scope['path'] == '/' or scope['path'].startswith('/static/'):
                    message['headers'] += [
                        (b'x-content-type-options', b'nosniff'),
                        (b'content-security-policy', b"default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; connect-src 'self'; font-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'")]
            await send(message)

        try:
            length = headers.get(b'content-length', b'0')
            if not length.isdigit() or int(length) > 65536:
                response = JSONResponse({'code': 40001, 'message': '请求体超过 64KB 或长度无效',
                                          'request_id': request_id, 'data': None}, status_code=413)
                await response(scope, receive, write)
            else:
                await self.app(scope, read, write)
        finally:
            logger.info('http_request request_id=%s method=%s path=%s status=%s latency_ms=%s',
                request_id, scope['method'], scope['path'], status, int((time.monotonic()-started)*1000))


def install_errors(app):
    def error(request, status, code, message):
        request_id = getattr(request.state, 'request_id', '')
        return JSONResponse({'code': code, 'message': message,
                            'request_id': request_id, 'data': None}, status_code=status,
                            headers={'X-Request-Id': request_id})

    @app.exception_handler(ServiceError)
    async def service_error(request, exc):
        return error(request, exc.status, exc.code, exc.message)

    @app.exception_handler(RequestValidationError)
    async def validation_error(request, exc):
        if request.url.path == '/api/query':
            # 保留已交付检索接口的响应约定。
            from fastapi.exception_handlers import request_validation_exception_handler
            return await request_validation_exception_handler(request, exc)
        return error(request, 400, 40001, '请求参数无效，请检查 UUID、必填字段、问题长度及分页参数')

    @app.exception_handler(HTTPException)
    async def http_error(request, exc):
        if request.url.path == '/api/query':
            return JSONResponse({'detail': exc.detail}, status_code=exc.status_code)
        return error(request, exc.status_code, 40401 if exc.status_code == 404 else 40001, str(exc.detail))

    @app.exception_handler(Exception)
    async def unexpected_error(request, exc):
        # 不记录 SDK 异常全文：其中可能包含连接信息或认证参数。
        logger.error('request_failed request_id=%s type=%s', getattr(request.state, 'request_id', ''), type(exc).__name__)
        return error(request, 500, 50000, '服务处理失败，请稍后重试')
