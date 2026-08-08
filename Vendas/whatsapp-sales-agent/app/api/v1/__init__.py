"""Roteador agregado da API v1."""

from fastapi import APIRouter

from app.api.v1 import admin, auth, catalog, health, orders, store, webhook

api_router = APIRouter()
api_router.include_router(webhook.router)
api_router.include_router(auth.router)
api_router.include_router(admin.router)
api_router.include_router(catalog.router)
api_router.include_router(orders.router)
api_router.include_router(store.router)

#: Health checks ficam fora do prefixo /api/v1 (montado direto em app.main).
health_router = health.router

__all__ = ["api_router", "health_router"]
