import asyncio
import json
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import AsyncExitStack, asynccontextmanager
from datetime import UTC, datetime
from time import perf_counter
from uuid import uuid4

from fastapi import FastAPI, Request, Response
from fastapi.exceptions import RequestValidationError
from pymongo.errors import PyMongoError
from starlette.exceptions import HTTPException

from app.api.chat import router as chat_router
from app.api.errors import APIError, error_response
from app.api.limits import RequestLimits
from app.api.repositories import router as repository_router
from app.api.routes import router
from app.config import Settings
from app.ingestion.errors import IngestionError
from app.ingestion.jobs import IngestionJobs
from app.rag.providers import GroqGenerator, MiniLMEmbedder
from app.rag.retrieval import Retriever
from app.rag.service import ChatError, ChatService
from app.storage.conversations import Conversations
from app.storage.mongo import create_client
from app.storage.repositories import Repositories
from app.storage.retrieval import AtlasRetrieval
from app.storage.sessions import Sessions

logger = logging.getLogger("repolens")


def create_app(config: Settings | None = None) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        settings = config if config is not None else Settings()
        app.state.settings = settings
        app.state.progress_slots = asyncio.Semaphore(settings.progress_socket_limit)
        async with AsyncExitStack() as resources:
            mongo = create_client(settings)
            app.state.mongo = mongo
            app.state.sessions = None
            app.state.ingestion = None
            app.state.chat = None
            if mongo is not None:
                resources.push_async_callback(mongo.close)
                app.state.sessions = Sessions(
                    mongo[settings.mongodb_database]["sessions"], settings.session_ttl_seconds
                )
            generator = GroqGenerator(settings) if settings.groq_api_key is not None else None
            app.state.generator = generator
            if generator is not None:
                resources.push_async_callback(generator.close)
            app.state.embedder = MiniLMEmbedder(settings)
            if mongo is not None:
                db = mongo[settings.mongodb_database]
                app.state.chat = ChatService(
                    Conversations(db),
                    Retriever(AtlasRetrieval(db), app.state.embedder, settings),
                    generator,
                    settings,
                )
                ingestion = IngestionJobs(
                    Repositories(db),
                    settings,
                    app.state.embedder,
                )
                app.state.ingestion = ingestion
                resources.push_async_callback(ingestion.close)
                try:
                    await ingestion.store.recover()
                    ingestion.recovered = True
                except PyMongoError:
                    logger.warning('{"event":"ingestion_recovery_pending"}')
            yield

    app = FastAPI(title="RepoLens API", version="0.1.0", lifespan=lifespan)
    app.add_middleware(RequestLimits)
    app.include_router(router, prefix="/api/v1")
    app.include_router(repository_router, prefix="/api/v1")
    app.include_router(chat_router, prefix="/api/v1")

    @app.exception_handler(ChatError)
    async def handle_chat_error(request: Request, exc: ChatError) -> Response:
        return error_response(request, APIError(exc.status, exc.code, str(exc)))

    @app.exception_handler(IngestionError)
    async def handle_ingestion_error(request: Request, exc: IngestionError) -> Response:
        return error_response(request, APIError(exc.status, exc.code, str(exc)))

    @app.exception_handler(APIError)
    async def handle_api_error(request: Request, exc: APIError) -> Response:
        return error_response(request, exc)

    @app.exception_handler(HTTPException)
    async def handle_http_error(request: Request, exc: HTTPException) -> Response:
        response = error_response(
            request, APIError(exc.status_code, "http_error", "HTTP request could not be completed.")
        )
        if exc.headers:
            response.headers.update(exc.headers)
        return response

    @app.exception_handler(RequestValidationError)
    async def handle_validation(request: Request, _exc: RequestValidationError) -> Response:
        return error_response(request, APIError(422, "invalid_request", "Request is invalid."))

    @app.exception_handler(PyMongoError)
    async def handle_mongo(request: Request, _exc: PyMongoError) -> Response:
        return error_response(
            request, APIError(503, "storage_unavailable", "Database is temporarily unavailable.")
        )

    @app.middleware("http")
    async def observe_request(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        request.state.request_id = uuid4().hex
        started = perf_counter()
        fields = {
            "request_id": request.state.request_id,
            "method": request.method,
            "timestamp": datetime.now(UTC).isoformat(),
        }
        try:
            response = await call_next(request)
        except Exception as exc:
            fields["error_type"] = type(exc).__name__
            response = error_response(
                request, APIError(500, "internal_error", "An unexpected error occurred.")
            )
        response.headers["X-Request-ID"] = request.state.request_id
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        logger.log(
            logging.ERROR if response.status_code >= 500 else logging.INFO,
            json.dumps(
                {
                    **fields,
                    "event": "http_request",
                    "route": getattr(request.scope.get("route"), "path", None),
                    "status": response.status_code,
                    "latency_ms": round((perf_counter() - started) * 1000, 2),
                }
            ),
        )
        return response

    return app


logging.basicConfig(level=logging.INFO, format="%(message)s")
for provider_logger in ("httpx", "httpx2", "httpcore", "groq"):
    logging.getLogger(provider_logger).setLevel(logging.WARNING)
app = create_app()
