from fastapi import APIRouter
from app.api.v1.routes.health import router as health_router
from app.api.v1.routes.auth import router as auth_router
from app.api.v1.routes.tickets import router as tickets_router
from app.api.v1.routes.knowledge import router as knowledge_router
from app.api.v1.routes.chat import router as chat_router
from app.api.v1.routes.ai import router as ai_router
from app.api.v1.routes.portal import router as portal_router
from app.api.v1.routes.integrations import router as integrations_router
from app.api.v1.routes.platform import router as platform_router
from app.api.v1.routes.tools import router as tools_router
from app.api.v1.routes.pg_gateway import router as pg_gateway_router
from app.api.v1.routes.bots import router as bots_router
from app.api.v1.routes.continuity import router as continuity_router

api_router = APIRouter()
api_router.include_router(health_router)
api_router.include_router(auth_router)
api_router.include_router(tickets_router)
api_router.include_router(knowledge_router)
api_router.include_router(chat_router)
api_router.include_router(ai_router)
api_router.include_router(portal_router)
api_router.include_router(integrations_router)
api_router.include_router(platform_router)
api_router.include_router(tools_router)
api_router.include_router(pg_gateway_router)
api_router.include_router(bots_router)
api_router.include_router(continuity_router)
