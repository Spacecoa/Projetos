"""Autenticação do painel administrativo."""

from __future__ import annotations

from datetime import timedelta

from fastapi import APIRouter, status
from sqlalchemy import func, select

from app.api.deps import AdminUser, CurrentUser, DBSession
from app.config import settings
from app.core.exceptions import AuthenticationError, ConflictError, NotFoundError
from app.core.logging import logger
from app.core.security import create_token, decode_token, hash_password, verify_password
from app.models.store import Store, User
from app.schemas.store import (
    LoginRequest,
    RefreshRequest,
    TokenResponse,
    UserCreate,
    UserResponse,
    UserUpdate,
)

router = APIRouter(prefix="/auth", tags=["autenticação"])


@router.post("/login", response_model=TokenResponse, summary="Autentica um usuário")
async def login(payload: LoginRequest, session: DBSession) -> TokenResponse:
    """Autentica pelo e-mail e senha e devolve o par de tokens.

    Raises:
        AuthenticationError: Credenciais inválidas ou usuário inativo.
    """
    statement = select(User).where(func.lower(User.email) == payload.email.lower())

    if payload.store_slug:
        store_result = await session.execute(
            select(Store.id).where(Store.slug == payload.store_slug)
        )
        store_id = store_result.scalar_one_or_none()
        if store_id is None:
            raise AuthenticationError("Credenciais inválidas")
        statement = statement.where(User.store_id == store_id)

    result = await session.execute(statement)
    users = list(result.scalars().all())

    if len(users) > 1:
        raise AuthenticationError("Este e-mail existe em mais de uma loja; informe 'store_slug'")

    user = users[0] if users else None
    # Verificação sempre executada para não vazar a existência do e-mail
    # pelo tempo de resposta.
    reference_hash = user.hashed_password if user else hash_password("dummy-password-0")
    valid = verify_password(payload.password, reference_hash)

    if user is None or not valid:
        logger.warning("Tentativa de login inválida", email=payload.email)
        raise AuthenticationError("E-mail ou senha incorretos")
    if not user.is_active:
        raise AuthenticationError("Usuário desativado")

    logger.info("Login realizado", user=user.email, role=user.role.value)
    return _build_token_response(user)


@router.post("/refresh", response_model=TokenResponse, summary="Renova o token de acesso")
async def refresh_token(payload: RefreshRequest, session: DBSession) -> TokenResponse:
    """Emite um novo par de tokens a partir de um refresh token válido."""
    claims = decode_token(payload.refresh_token, expected_type="refresh")

    import uuid as uuid_module

    try:
        user_id = uuid_module.UUID(str(claims.get("sub")))
    except (ValueError, TypeError) as exc:
        raise AuthenticationError("Token inválido") from exc

    user = await session.get(User, user_id)
    if user is None or not user.is_active:
        raise AuthenticationError("Usuário inativo ou inexistente")

    return _build_token_response(user)


@router.get("/me", response_model=UserResponse, summary="Dados do usuário autenticado")
async def me(user: CurrentUser) -> UserResponse:
    """Retorna o perfil do usuário do token."""
    return UserResponse.model_validate(user)


@router.post(
    "/users",
    response_model=UserResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Cria um usuário do painel",
)
async def create_user(payload: UserCreate, session: DBSession, admin: AdminUser) -> UserResponse:
    """Cria um usuário na loja do administrador autenticado.

    Raises:
        ConflictError: E-mail já cadastrado na loja.
    """
    store_id = payload.store_id or admin.store_id

    existing = await session.execute(
        select(User).where(
            User.store_id == store_id, func.lower(User.email) == payload.email.lower()
        )
    )
    if existing.scalar_one_or_none() is not None:
        raise ConflictError(f"Já existe um usuário com o e-mail {payload.email} nesta loja")

    user = User(
        store_id=store_id,
        email=payload.email.lower(),
        full_name=payload.full_name,
        hashed_password=hash_password(payload.password),
        role=payload.role,
        phone=payload.phone,
        is_active=payload.is_active,
        is_available=payload.is_available,
    )
    session.add(user)
    await session.flush()

    logger.info("Usuário criado", email=user.email, role=user.role.value, by=admin.email)
    return UserResponse.model_validate(user)


@router.get("/users", response_model=list[UserResponse], summary="Lista os usuários da loja")
async def list_users(session: DBSession, admin: AdminUser) -> list[UserResponse]:
    """Lista os usuários da loja do administrador."""
    result = await session.execute(
        select(User).where(User.store_id == admin.store_id).order_by(User.full_name)
    )
    return [UserResponse.model_validate(user) for user in result.scalars().all()]


@router.put("/users/{user_id}", response_model=UserResponse, summary="Atualiza um usuário")
async def update_user(
    user_id: str, payload: UserUpdate, session: DBSession, admin: AdminUser
) -> UserResponse:
    """Atualiza um usuário da mesma loja do administrador."""
    import uuid as uuid_module

    try:
        parsed_id = uuid_module.UUID(user_id)
    except ValueError as exc:
        raise NotFoundError("Usuário", user_id) from exc

    user = await session.get(User, parsed_id)
    if user is None or user.store_id != admin.store_id:
        raise NotFoundError("Usuário", user_id)

    data = payload.model_dump(exclude_unset=True)
    password = data.pop("password", None)
    for field, value in data.items():
        setattr(user, field, value)
    if password:
        user.hashed_password = hash_password(password)

    await session.flush()
    logger.info("Usuário atualizado", email=user.email, by=admin.email)
    return UserResponse.model_validate(user)


def _build_token_response(user: User) -> TokenResponse:
    """Monta o par de tokens de um usuário autenticado."""
    access = create_token(
        str(user.id),
        store_id=str(user.store_id),
        role=user.role,
        token_type="access",
    )
    refresh = create_token(
        str(user.id),
        store_id=str(user.store_id),
        role=user.role,
        token_type="refresh",
        expires_delta=timedelta(minutes=settings.refresh_token_expire_minutes),
    )
    return TokenResponse(
        access_token=access,
        refresh_token=refresh,
        expires_in=settings.access_token_expire_minutes * 60,
        user=UserResponse.model_validate(user),
    )
