"""运行 python start.py 启动学习助手。"""
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, field_validator

from app.config import PROJECT_ROOT, Settings, load_settings
from app.core.keyword import KeywordIndex, KeywordIndexError
from app.core.retrieval import RetrievalService

logger = logging.getLogger(__name__)


class QueryRequest(BaseModel):
    question: str = Field(min_length=1, max_length=2000)
    subjects: list[str] | None = None
    top_k: int | None = Field(default=None, ge=1, le=100)
    parent_limit: int | None = Field(default=None, ge=1, le=100)

    @field_validator('question')
    @classmethod
    def check_question(cls, value):
        if not value.strip():
            raise ValueError('问题不能为空')
        return value.strip()


class QueryHit(BaseModel):
    parent_id: str
    score: float
    text: str
    source: str
    subject: str
    title: str
    page_start: int
    page_end: int


class QueryResponse(BaseModel):
    question: str
    count: int
    results: list[QueryHit]


def create_app(settings: Settings | None = None, retrieval=None, backend=None, initialize=True) -> FastAPI:
    config = settings or load_settings()

    @asynccontextmanager
    async def lifespan(app):
        if retrieval is not None or backend is not None or not initialize:
            app.state.retrieval = retrieval
            app.state.backend = backend
            yield
            return
        from app.clients import create_clients
        from app.core.backend import Backend
        from app.core.rag import RAGService
        from app.core.repository import Repository
        from logging.handlers import RotatingFileHandler
        from pathlib import Path
        log_path = Path(config.logger.log_file)
        log_path.parent.mkdir(parents=True, exist_ok=True)
        app_logger = logging.getLogger('app')
        handler = RotatingFileHandler(log_path, maxBytes=50*1024*1024, backupCount=5, encoding='utf-8')
        handler.setFormatter(logging.Formatter('%(asctime)s %(levelname)s %(name)s %(message)s'))
        app_logger.addHandler(handler)
        app_logger.setLevel(logging.INFO)
        try:
            async with create_clients(config) as clients:
                if not config.llm.api_key.get_secret_value():
                    raise RuntimeError('请配置 [llm] api_key 或 DASHSCOPE_API_KEY')
                from urllib.parse import urlsplit
                url = urlsplit(config.llm.dashscope_base_url)
                if url.scheme not in ('http', 'https') or not url.netloc:
                    raise RuntimeError('LLM base_url 无效')
                repository = Repository(clients.mysql)
                await clients.mysql.ping()
                await repository.initialize()
                index = KeywordIndex(config)
                await index.refresh()
                if not (await index.stats())['chunks']:
                    raise RuntimeError('关键词资料索引为空，请先导入课程资料')
                try:
                    await clients.redis.ping()
                except Exception:
                    logger.warning('redis_startup_fallback')
                app.state.retrieval = RetrievalService(config, index)
                app.state.backend = Backend(config, clients, repository,
                    RAGService(config, app.state.retrieval, clients.llm))
                yield
        finally:
            app_logger.removeHandler(handler)
            handler.close()

    application = FastAPI(title='Smart-Learn 学习助手', version='1.0.0', lifespan=lifespan)
    from app.api.routes import router
    from app.core.http import RequestMiddleware, install_errors
    application.add_middleware(RequestMiddleware)
    install_errors(application)
    application.include_router(router)
    static_dir = PROJECT_ROOT / 'app/static'
    application.mount('/static', StaticFiles(directory=static_dir), name='static')

    @application.get('/', include_in_schema=False)
    async def index():
        return FileResponse(static_dir / 'index.html', headers={'Cache-Control': 'no-store'})

    @application.post('/api/query', response_model=QueryResponse)
    async def query(payload: QueryRequest, request: Request):
        if payload.subjects and not set(payload.subjects) <= set(config.app.valid_sources):
            raise HTTPException(400, '包含不支持的学科')
        top_k = payload.top_k if payload.top_k is not None else config.retrieval.retrieval_k
        parents = payload.parent_limit if payload.parent_limit is not None else config.retrieval.candidate_m
        if parents > top_k:
            raise HTTPException(400, 'parent_limit 不能大于 top_k')
        if request.app.state.retrieval is None:
            raise HTTPException(503, '关键词索引尚未初始化')
        try:
            results = await request.app.state.retrieval.query(payload.question, payload.subjects,
                                                              top_k, parents)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        except KeywordIndexError as exc:
            raise HTTPException(503, '关键词索引不可用，请重新导入资料') from exc
        return QueryResponse(question=payload.question, count=len(results), results=results)

    return application


app = create_app()
