# FastAPI 的应用入口。lifespan 为每个服务进程装配共享依赖，接口在执行请求时按需取得数据库会话。
import logging
from contextlib import ExitStack, asynccontextmanager
from functools import partial

from fastapi import FastAPI
from redis import Redis
from redis.backoff import NoBackoff
from redis.retry import Retry

from .api.conversations import router as conversations_router
from .api.document_review import router as document_review_router
from .api.feedback import router as feedback_router
from .api.frontend import router as frontend_router
from .api.knowledge_bases import (
    router as knowledge_base_router,
)
from .api.model_usage import router as model_usage_router
from .api.qa import router as qa_router
from .api.quality import router as quality_router
from .api.system import router as system_router
from .api.verification import router as verification_router
from .config import Settings
from .db.session import (
    create_database_engine,
    create_session_factory,
    verify_database_connection,
)
from .documents.document_list_cache import DocumentListCache
from .documents.shared_manufacturing_library import SharedManufacturingLibrary
from .governance.redis_client import (
    create_redis_client,
    verify_redis_connection,
)
from .governance.tenant_concurrency_limiter import (
    TenantConcurrencyLimiter,
)
from .governance.tenant_rate_limiter import TenantRateLimiter
from .knowledge.answer_service import AnswerService
from .knowledge.conversation.service import (
    ConversationAnswerService,
    ConversationResolver,
)
from .knowledge.retrieval.keyword_repository import verify_keyword_index
from .knowledge.retrieval.milvus_store import MilvusVectorStore
from .knowledge.retrieval_service import RetrievalService
from .monitoring.metrics import observe_http_request
from .security.oidc import OidcTokenVerifier


def configure_application_logging(
    level_name: str,
) -> None:
    """配置 backend.app 下的应用日志。"""
    application_logger = logging.getLogger(
        "backend.app"
    )
    application_logger.setLevel(level_name)

    if not application_logger.handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(
            logging.Formatter("%(message)s")
        )
        application_logger.addHandler(handler)

    # 防止继续传递给根日志器而重复输出。
    application_logger.propagate = False


@asynccontextmanager
async def lifespan(
    app: FastAPI, *, settings: Settings | None = None, configure_logging: bool = True,
):
    """初始化应用服务，并在关闭时释放数据库连接。"""
    with ExitStack() as stack:
        if settings is None:
            settings = Settings()
        app.state.settings = settings

        if configure_logging:
            configure_application_logging(settings.log_level)

        app.state.oidc_token_verifier = OidcTokenVerifier(
            issuer=settings.oidc_issuer,
            audience=settings.oidc_audience,
            jwks_url=settings.oidc_jwks_url,
        )

        database_engine = create_database_engine(
            settings.database_url
        )

        #即使后续初始化失败，也释放连接池
        stack.callback(database_engine.dispose)

        # API 启动时检查数据库、全文索引和向量库的可用性，结构初始化由部署流程负责。
        verify_database_connection(database_engine)
        verify_keyword_index(database_engine)
        vector_store = MilvusVectorStore(settings)
        vector_store.verify()
        app.state.vector_store = vector_store

        redis_client = create_redis_client(
            settings.redis_url,
            connect_timeout_seconds=(
                settings.redis_connect_timeout_seconds
            ),
            socket_timeout_seconds=(
                settings.redis_socket_timeout_seconds
            ),
        )

        stack.callback(redis_client.close)
        verify_redis_connection(redis_client)

        app.state.redis_client = redis_client
        app.state.tenant_rate_limiter = (
            TenantRateLimiter(redis_client)
        )
        app.state.tenant_concurrency_limiter = (
            TenantConcurrencyLimiter(redis_client)
        )
        app.state.document_list_cache = None
        if settings.document_list_cache_redis_url:
            cache_client = Redis.from_url(
                settings.document_list_cache_redis_url,
                socket_connect_timeout=0.1,
                socket_timeout=0.1,
                retry=Retry(NoBackoff(), 0),
            )
            stack.callback(cache_client.close)
            app.state.document_list_cache = DocumentListCache(
                cache_client,
                namespace=settings.document_list_cache_namespace,
            )
        app.state.database_engine = database_engine
        app.state.database_session_factory = (
            create_session_factory(database_engine)
        )
        app.state.shared_manufacturing_library = None
        if settings.shared_manufacturing_source_url:
            if settings.shared_manufacturing_source_storage_dir is None:
                raise RuntimeError("共享资料需要原件目录。")
            source_engine = create_database_engine(settings.shared_manufacturing_source_url)
            stack.callback(source_engine.dispose)
            app.state.shared_manufacturing_library = SharedManufacturingLibrary(
                create_session_factory(source_engine), settings.shared_manufacturing_kb_ids,
                settings.shared_manufacturing_source_storage_dir,
            )

        # 单轮和多轮问答共享回答服务，多轮入口另外负责解析和保存会话上下文。
        retrieval_service = RetrievalService(
            settings=settings, vector_store=vector_store
        )

        answer_service = AnswerService(
            settings=settings,
            retrieval_service=retrieval_service,
        )

        app.state.answer_service = answer_service
        app.state.conversation_answer_service = ConversationAnswerService(
            answer_service, ConversationResolver(settings),
        )

        yield


def create_app(settings: Settings | None = None, *, configure_logging: bool = True) -> FastAPI:
    """Construct a workspace with its own settings and dependency lifecycle."""
    app = FastAPI(
        title="企业内部智能助手",
        version="1.0.0",
        lifespan=partial(lifespan, settings=settings, configure_logging=configure_logging),
    )

    app.middleware("http")(observe_http_request)

    app.include_router(qa_router)
    app.include_router(conversations_router)
    app.include_router(knowledge_base_router)
    app.include_router(document_review_router)
    app.include_router(system_router)
    app.include_router(frontend_router)
    app.include_router(model_usage_router)
    app.include_router(feedback_router)
    app.include_router(quality_router)
    app.include_router(verification_router)
    return app


app = create_app()
