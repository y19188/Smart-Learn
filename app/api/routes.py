from typing import Annotated, Any
from uuid import UUID

import anyio
from fastapi import APIRouter, Depends, Header, Query, Request
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, Field, field_validator

from app.core.errors import ServiceError

router = APIRouter(prefix='/api')


class Envelope(BaseModel):
    code: int = 0
    message: str = 'ok'
    request_id: str
    data: Any = None


class SessionRequest(BaseModel):
    title: str = Field(default='新会话', max_length=200)


class ChatRequest(BaseModel):
    session_id: UUID
    question: str = Field(min_length=1, max_length=2000)
    subjects: list[str] | None = Field(default=None, max_length=5)

    @field_validator('question')
    @classmethod
    def question_not_empty(cls, value):
        if not value.strip():
            raise ValueError('问题不能为空')
        return value.strip()


def current_client(x_client_id: Annotated[UUID, Header()]) -> str:
    return str(x_client_id)


ClientId = Annotated[str, Depends(current_client)]


def backend(request: Request):
    if not getattr(request.app.state, 'backend', None):
        raise ServiceError(503, 50301, '后端服务尚未初始化')
    return request.app.state.backend


Service = Annotated[Any, Depends(backend)]


def ok(request, data, status=200):
    return JSONResponse(jsonable_encoder({'code': 0, 'message': 'ok',
                        'request_id': request.state.request_id, 'data': data}), status_code=status)


@router.get('/health')
async def health():
    return {'status': 'ok'}


@router.get('/health/ready')
async def ready(service: Service):
    healthy, data = await service.readiness()
    return JSONResponse(data, status_code=200 if healthy else 503)


@router.get('/subjects', response_model=Envelope)
async def subjects(request: Request, client: ClientId, service: Service):
    return ok(request, await service.subjects())


@router.post('/sessions', status_code=201, response_model=Envelope)
async def create_session(request: Request, client: ClientId, service: Service,
                         payload: SessionRequest | None = None):
    row = await service.repo.create(client, payload.title.strip() if payload else '新会话')
    from app.core.repository import timestamp
    return ok(request, {'session_id': row['id'], 'title': row['title'],
                        'created_at': timestamp(row['created_at'])}, 201)


@router.get('/sessions', response_model=Envelope)
async def list_sessions(request: Request, client: ClientId, service: Service,
                        limit: int = Query(default=20, ge=1, le=100),
                        cursor: str | None = Query(default=None, max_length=1024)):
    return ok(request, await service.repo.sessions(client, limit, cursor))


@router.get('/sessions/{session_id}/messages', response_model=Envelope)
async def messages(session_id: UUID, request: Request, client: ClientId, service: Service,
                   limit: int = Query(default=20, ge=1, le=100),
                   before_id: int | None = Query(default=None, ge=1)):
    return ok(request, await service.repo.messages(str(session_id), client, limit, before_id))


@router.delete('/sessions/{session_id}/messages', response_model=Envelope)
async def clear_messages(session_id: UUID, request: Request, client: ClientId, service: Service):
    async with service.guard(str(session_id)):
        deleted = await service.repo.clear(str(session_id), client)
        await service.invalidate(str(session_id))
    return ok(request, {'deleted': deleted})


@router.delete('/sessions/{session_id}', response_model=Envelope)
async def delete_session(session_id: UUID, request: Request, client: ClientId, service: Service):
    async with service.guard(str(session_id)):
        await service.repo.delete(str(session_id), client)
        await service.invalidate(str(session_id))
    return ok(request, {'deleted': True})


@router.post('/chat', response_model=Envelope)
async def chat(payload: ChatRequest, request: Request, client: ClientId, service: Service):
    if len(payload.question) > service.settings.app.max_question_chars:
        raise ServiceError(400, 40001, '问题超过配置的字数上限')
    return ok(request, await service.chat(str(payload.session_id), client, payload.question,
                                         payload.subjects, request.state.request_id))


@router.post('/chat/stream', responses={200: {'content': {'text/event-stream': {}}}})
async def stream(payload: ChatRequest, request: Request, client: ClientId, service: Service):
    if len(payload.question) > service.settings.app.max_question_chars:
        raise ServiceError(400, 40001, '问题超过配置的字数上限')
    guard = service.guard(str(payload.session_id))
    await guard.__aenter__()
    run = None
    try:
        run = await service.begin(str(payload.session_id), client, payload.question, payload.subjects,
                                  request.state.request_id, streaming=True)
        return StreamingResponse(service.stream(run, request, guard), media_type='text/event-stream',
            headers={'Cache-Control': 'no-cache', 'Connection': 'keep-alive', 'X-Accel-Buffering': 'no'})
    except BaseException:
        with anyio.CancelScope(shield=True):
            if run is not None:
                await service.finish(run, 'interrupted')
                await service.cleanup_stream(run)
            await guard.__aexit__(None, None, None)
        raise


@router.post('/chat/stream/{request_id}/stop', response_model=Envelope)
async def stop(request_id: str, request: Request, client: ClientId, service: Service):
    if len(request_id) > 128:
        raise ServiceError(400, 40001, 'request_id 无效')
    return ok(request, await service.stop(request_id, client))
