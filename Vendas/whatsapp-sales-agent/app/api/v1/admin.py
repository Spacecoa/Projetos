"""Painel administrativo: conversas, clientes, fila de handoff, analytics e LGPD."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Annotated, Any

from fastapi import APIRouter, Query, Request
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy import func, select

from app.api.deps import (
    AdminUser,
    AnalyticsServiceDep,
    AttendantUser,
    ConversationServiceDep,
    CurrentStore,
    DBSession,
    HandoffServiceDep,
    ManagerUser,
    Pagination,
    ReadOnlyUser,
)
from app.core.exceptions import NotFoundError, ValidationError
from app.core.logging import logger
from app.models.conversation import Conversation
from app.models.customer import Customer
from app.models.message import Message
from app.models.order import Order
from app.schemas.analytics import (
    DashboardResponse,
    FunnelResponse,
    PerformanceResponse,
    SalesReportResponse,
    SegmentsResponse,
)
from app.schemas.common import MessageResponse, PaginatedResponse
from app.schemas.conversation import (
    AssignHandoffRequest,
    ConversationDetailResponse,
    ConversationResponse,
    HandoffQueueResponse,
    ReleaseRequest,
    ResolveHandoffRequest,
    SendMessageRequest,
    TakeoverRequest,
)
from app.schemas.conversation import (
    MessageResponse as MessageSchema,
)
from app.schemas.customer import CustomerResponse, CustomerUpdate, LGPDExportResponse
from app.utils.constants import ConversationState, ConversationStatus
from app.utils.helpers import first

router = APIRouter(prefix="/admin", tags=["administração"])

templates = Jinja2Templates(directory="app/templates")


# ---------------------------------------------------------------------------
# Dashboard
# ---------------------------------------------------------------------------


@router.get("/dashboard", response_model=DashboardResponse, summary="Resumo do painel")
async def dashboard(
    store: CurrentStore, analytics: AnalyticsServiceDep, _user: ReadOnlyUser
) -> DashboardResponse:
    """Indicadores do dia comparados com o dia anterior."""
    return DashboardResponse.model_validate(await analytics.get_dashboard_summary(store.id))


@router.get(
    "/dashboard/html",
    response_class=HTMLResponse,
    include_in_schema=False,
    summary="Painel HTML mínimo",
)
async def dashboard_html(
    request: Request,
    store: CurrentStore,
    analytics: AnalyticsServiceDep,
    handoff: HandoffServiceDep,
    _user: ReadOnlyUser,
) -> HTMLResponse:
    """Renderiza um painel HTML simples com os indicadores principais."""
    summary = await analytics.get_dashboard_summary(store.id)
    queue = await handoff.get_queue_status(store.id)
    return templates.TemplateResponse(
        request=request,
        name="admin/dashboard.html",
        context={"store": store, "summary": summary, "queue": queue},
    )


# ---------------------------------------------------------------------------
# Conversas
# ---------------------------------------------------------------------------


@router.get(
    "/conversations",
    response_model=PaginatedResponse[ConversationResponse],
    summary="Lista conversas",
)
async def list_conversations(
    session: DBSession,
    store: CurrentStore,
    pagination: Pagination,
    user: ReadOnlyUser,
    conversation_status: Annotated[ConversationStatus | None, Query(alias="status")] = None,
    state: Annotated[ConversationState | None, Query()] = None,
    phone: Annotated[str | None, Query()] = None,
    assigned_to_me: Annotated[bool, Query()] = False,
    unassigned_only: Annotated[bool, Query()] = False,
) -> PaginatedResponse[ConversationResponse]:
    """Lista as conversas da loja com filtros."""
    conditions: list[Any] = [Conversation.store_id == store.id]
    if conversation_status is not None:
        conditions.append(Conversation.status == conversation_status)
    if state is not None:
        conditions.append(Conversation.current_state == state)
    if phone:
        conditions.append(Conversation.phone.ilike(f"%{phone}%"))
    if assigned_to_me:
        conditions.append(Conversation.assigned_human_id == user.id)
    if unassigned_only:
        conditions.append(Conversation.assigned_human_id.is_(None))

    total = (
        await session.execute(select(func.count(Conversation.id)).where(*conditions))
    ).scalar_one()

    result = await session.execute(
        select(Conversation)
        .where(*conditions)
        .order_by(Conversation.last_message_at.desc())
        .offset(pagination["offset"])
        .limit(pagination["page_size"])
    )

    return PaginatedResponse.create(
        [
            ConversationResponse.model_validate(conversation)
            for conversation in result.scalars().all()
        ],
        total=int(total),
        page=pagination["page"],
        page_size=pagination["page_size"],
    )


@router.get(
    "/conversations/{conversation_id}",
    response_model=ConversationDetailResponse,
    summary="Detalha uma conversa",
)
async def get_conversation(
    conversation_id: uuid.UUID,
    session: DBSession,
    store: CurrentStore,
    _user: ReadOnlyUser,
    message_limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> ConversationDetailResponse:
    """Retorna a conversa com histórico de mensagens e dados do cliente."""
    conversation = await _get_conversation(session, store.id, conversation_id)

    result = await session.execute(
        select(Message)
        .where(Message.conversation_id == conversation.id)
        .order_by(Message.created_at.desc())
        .limit(message_limit)
    )
    messages = list(reversed(result.scalars().all()))

    customer_data: dict[str, Any] | None = None
    if conversation.customer_id:
        customer = await session.get(Customer, conversation.customer_id)
        if customer is not None:
            customer_data = customer.to_dict()

    payload = ConversationResponse.model_validate(conversation).model_dump()
    return ConversationDetailResponse(
        **payload,
        messages=[MessageSchema.model_validate(message) for message in messages],
        customer=customer_data,
        cart_total=float(conversation.cart_total),
    )


@router.post(
    "/conversations/{conversation_id}/takeover",
    response_model=ConversationResponse,
    summary="Assume uma conversa",
)
async def takeover_conversation(
    conversation_id: uuid.UUID,
    payload: TakeoverRequest,
    session: DBSession,
    store: CurrentStore,
    handoff: HandoffServiceDep,
    user: AttendantUser,
) -> ConversationResponse:
    """Um atendente assume o controle da conversa; o bot para de responder."""
    conversation = await _get_conversation(session, store.id, conversation_id)
    request = await handoff.takeover(conversation, user.id)

    if payload.note:
        request.reason_detail = payload.note
    await session.flush()

    logger.info(
        "Conversa assumida por humano",
        conversation_id=str(conversation_id),
        by=user.email,
    )
    return ConversationResponse.model_validate(conversation)


@router.post(
    "/conversations/{conversation_id}/release",
    response_model=ConversationResponse,
    summary="Devolve a conversa ao bot",
)
async def release_conversation(
    conversation_id: uuid.UUID,
    payload: ReleaseRequest,
    session: DBSession,
    store: CurrentStore,
    conversations: ConversationServiceDep,
    handoff: HandoffServiceDep,
    user: AttendantUser,
) -> ConversationResponse:
    """Encerra o atendimento humano (comando ``/voltar``)."""
    conversation = await _get_conversation(session, store.id, conversation_id)

    queue = await handoff.get_queue_status(store.id)
    active = first(
        item for item in queue["items"] if item["conversation_id"] == str(conversation_id)
    )
    if active is not None:
        await handoff.resolve_handoff(
            uuid.UUID(active["id"]),
            store_id=store.id,
            note=payload.note,
            return_to_bot=payload.return_to_bot,
        )
    elif payload.return_to_bot:
        await conversations.return_to_bot(conversation)

    logger.info(
        "Conversa liberada",
        conversation_id=str(conversation_id),
        return_to_bot=payload.return_to_bot,
        by=user.email,
    )
    return ConversationResponse.model_validate(conversation)


@router.post(
    "/conversations/{conversation_id}/messages",
    response_model=MessageResponse,
    summary="Envia mensagem manual",
)
async def send_manual_message(
    conversation_id: uuid.UUID,
    payload: SendMessageRequest,
    session: DBSession,
    store: CurrentStore,
    conversations: ConversationServiceDep,
    user: AttendantUser,
) -> MessageResponse:
    """Envia uma mensagem escrita pelo atendente ao cliente."""
    conversation = await _get_conversation(session, store.id, conversation_id)
    sent = await conversations.send_manual_message(conversation, payload.content, user_id=user.id)
    if not sent:
        return MessageResponse(success=False, message="Falha ao enviar pelo WhatsApp")
    return MessageResponse(message="Mensagem enviada")


@router.delete(
    "/conversations/{conversation_id}",
    response_model=MessageResponse,
    summary="Encerra uma conversa",
)
async def close_conversation(
    conversation_id: uuid.UUID,
    session: DBSession,
    store: CurrentStore,
    conversations: ConversationServiceDep,
    user: AttendantUser,
) -> MessageResponse:
    """Encerra a conversa e libera as reservas de estoque."""
    conversation = await _get_conversation(session, store.id, conversation_id)
    await conversations.close_conversation(conversation)
    logger.info("Conversa encerrada", conversation_id=str(conversation_id), by=user.email)
    return MessageResponse(message="Conversa encerrada")


# ---------------------------------------------------------------------------
# Fila de atendimento humano
# ---------------------------------------------------------------------------


@router.get(
    "/handoff-queue",
    response_model=HandoffQueueResponse,
    summary="Fila de atendimento humano",
)
async def handoff_queue(
    store: CurrentStore, handoff: HandoffServiceDep, _user: ReadOnlyUser
) -> HandoffQueueResponse:
    """Situação da fila de atendimentos aguardando um humano."""
    return HandoffQueueResponse.model_validate(await handoff.get_queue_status(store.id))


@router.post(
    "/handoff-queue/{handoff_id}/assign",
    response_model=MessageResponse,
    summary="Atribui um atendimento",
)
async def assign_handoff(
    handoff_id: uuid.UUID,
    payload: AssignHandoffRequest,
    store: CurrentStore,
    handoff: HandoffServiceDep,
    user: AttendantUser,
) -> MessageResponse:
    """Atribui um atendimento da fila a um usuário."""
    await handoff.assign_human(handoff_id, payload.user_id, store_id=store.id)
    logger.info("Atendimento atribuído", handoff_id=str(handoff_id), by=user.email)
    return MessageResponse(message="Atendimento atribuído")


@router.post(
    "/handoff-queue/{handoff_id}/resolve",
    response_model=MessageResponse,
    summary="Encerra um atendimento",
)
async def resolve_handoff(
    handoff_id: uuid.UUID,
    payload: ResolveHandoffRequest,
    store: CurrentStore,
    handoff: HandoffServiceDep,
    user: AttendantUser,
) -> MessageResponse:
    """Encerra o atendimento humano e opcionalmente devolve ao bot."""
    await handoff.resolve_handoff(
        handoff_id,
        store_id=store.id,
        note=payload.note,
        return_to_bot=payload.return_to_bot,
    )
    logger.info("Atendimento encerrado", handoff_id=str(handoff_id), by=user.email)
    return MessageResponse(message="Atendimento encerrado")


# ---------------------------------------------------------------------------
# Clientes
# ---------------------------------------------------------------------------


@router.get(
    "/customers",
    response_model=PaginatedResponse[CustomerResponse],
    summary="Lista clientes",
)
async def list_customers(
    session: DBSession,
    store: CurrentStore,
    pagination: Pagination,
    _user: ReadOnlyUser,
    search: Annotated[str | None, Query(description="Busca por nome ou telefone")] = None,
    blocked: Annotated[bool | None, Query()] = None,
) -> PaginatedResponse[CustomerResponse]:
    """Lista os clientes da loja."""
    conditions: list[Any] = [Customer.store_id == store.id]
    if search:
        conditions.append(
            (Customer.name.ilike(f"%{search}%")) | (Customer.phone.ilike(f"%{search}%"))
        )
    if blocked is not None:
        conditions.append(Customer.is_blocked.is_(blocked))

    total = (await session.execute(select(func.count(Customer.id)).where(*conditions))).scalar_one()

    result = await session.execute(
        select(Customer)
        .where(*conditions)
        .order_by(Customer.last_contact_at.desc())
        .offset(pagination["offset"])
        .limit(pagination["page_size"])
    )

    return PaginatedResponse.create(
        [CustomerResponse.from_model(customer) for customer in result.scalars().all()],
        total=int(total),
        page=pagination["page"],
        page_size=pagination["page_size"],
    )


@router.get(
    "/customers/{customer_id}",
    response_model=CustomerResponse,
    summary="Detalha um cliente",
)
async def get_customer(
    customer_id: uuid.UUID, session: DBSession, store: CurrentStore, _user: ReadOnlyUser
) -> CustomerResponse:
    """Retorna um cliente da loja."""
    customer = await _get_customer(session, store.id, customer_id)
    return CustomerResponse.from_model(customer)


@router.put(
    "/customers/{customer_id}",
    response_model=CustomerResponse,
    summary="Atualiza um cliente",
)
async def update_customer(
    customer_id: uuid.UUID,
    payload: CustomerUpdate,
    session: DBSession,
    store: CurrentStore,
    user: AttendantUser,
) -> CustomerResponse:
    """Atualiza os dados cadastrais de um cliente."""
    customer = await _get_customer(session, store.id, customer_id)

    data = payload.model_dump(exclude_unset=True)
    # E-mail e CPF passam pelas properties para serem criptografados.
    for field in ("email", "cpf"):
        if field in data:
            setattr(customer, field, data.pop(field))
    for field, value in data.items():
        setattr(customer, field, value)

    await session.flush()
    logger.info("Cliente atualizado", customer_id=str(customer_id), by=user.email)
    return CustomerResponse.from_model(customer)


# ---------------------------------------------------------------------------
# LGPD
# ---------------------------------------------------------------------------


@router.get(
    "/customers/{customer_id}/lgpd/export",
    response_model=LGPDExportResponse,
    summary="Exporta os dados pessoais (LGPD)",
)
async def export_customer_data(
    customer_id: uuid.UUID, session: DBSession, store: CurrentStore, user: ManagerUser
) -> LGPDExportResponse:
    """Exporta todos os dados pessoais do titular (LGPD, art. 18, V)."""
    customer = await _get_customer(session, store.id, customer_id)

    conversations = (
        (await session.execute(select(Conversation).where(Conversation.customer_id == customer_id)))
        .scalars()
        .all()
    )

    conversation_ids = [conversation.id for conversation in conversations]
    messages: list[Message] = []
    if conversation_ids:
        messages = list(
            (
                await session.execute(
                    select(Message)
                    .where(Message.conversation_id.in_(conversation_ids))
                    .order_by(Message.created_at)
                )
            )
            .scalars()
            .all()
        )

    orders = (
        (await session.execute(select(Order).where(Order.customer_id == customer_id)))
        .scalars()
        .all()
    )

    logger.info("Exportação LGPD realizada", customer_id=str(customer_id), by=user.email)
    return LGPDExportResponse(
        customer=customer.to_lgpd_export(),
        conversations=[conversation.to_dict() for conversation in conversations],
        messages=[message.to_dict() for message in messages],
        orders=[order.to_dict() for order in orders],
        exported_at=datetime.now(UTC),
    )


@router.delete(
    "/customers/{customer_id}/lgpd",
    response_model=MessageResponse,
    summary="Anonimiza os dados pessoais (LGPD)",
)
async def delete_customer_data(
    customer_id: uuid.UUID,
    session: DBSession,
    store: CurrentStore,
    user: AdminUser,
    confirm: Annotated[bool, Query(description="Confirmação explícita do titular")] = False,
) -> MessageResponse:
    """Anonimiza os dados pessoais do titular (LGPD, art. 18, VI).

    Os pedidos são mantidos por obrigação fiscal, mas sem qualquer vínculo com
    dados que identifiquem a pessoa.

    Raises:
        ValidationError: Confirmação ausente.
    """
    if not confirm:
        raise ValidationError(
            "Informe confirm=true para confirmar a anonimização — a operação é irreversível"
        )

    customer = await _get_customer(session, store.id, customer_id)
    customer.anonymize()

    await session.execute(select(Conversation).where(Conversation.customer_id == customer_id))
    await session.flush()

    logger.warning(
        "Dados de cliente anonimizados (LGPD)",
        customer_id=str(customer_id),
        by=user.email,
    )
    return MessageResponse(message="Dados pessoais anonimizados com sucesso")


# ---------------------------------------------------------------------------
# Analytics
# ---------------------------------------------------------------------------


@router.get("/analytics/sales", response_model=SalesReportResponse, summary="Relatório de vendas")
async def sales_report(
    store: CurrentStore,
    analytics: AnalyticsServiceDep,
    _user: ReadOnlyUser,
    start: Annotated[datetime | None, Query()] = None,
    end: Annotated[datetime | None, Query()] = None,
) -> SalesReportResponse:
    """Receita, ticket médio e produtos mais vendidos no período."""
    return SalesReportResponse.model_validate(
        await analytics.get_sales_report(store.id, start=start, end=end)
    )


@router.get("/analytics/funnel", response_model=FunnelResponse, summary="Funil de conversão")
async def conversion_funnel(
    store: CurrentStore,
    analytics: AnalyticsServiceDep,
    _user: ReadOnlyUser,
    start: Annotated[datetime | None, Query()] = None,
    end: Annotated[datetime | None, Query()] = None,
) -> FunnelResponse:
    """Taxa de conversão por etapa do atendimento."""
    return FunnelResponse.model_validate(
        await analytics.get_conversation_funnel(store.id, start=start, end=end)
    )


@router.get(
    "/analytics/performance",
    response_model=PerformanceResponse,
    summary="Performance do agente",
)
async def agent_performance(
    store: CurrentStore,
    analytics: AnalyticsServiceDep,
    _user: ReadOnlyUser,
    start: Annotated[datetime | None, Query()] = None,
    end: Annotated[datetime | None, Query()] = None,
) -> PerformanceResponse:
    """Tempo de resposta, taxa de resolução e satisfação."""
    return PerformanceResponse.model_validate(
        await analytics.get_agent_performance(store.id, start=start, end=end)
    )


@router.get(
    "/analytics/segments",
    response_model=SegmentsResponse,
    summary="Segmentação RFM de clientes",
)
async def customer_segments(
    store: CurrentStore, analytics: AnalyticsServiceDep, _user: ManagerUser
) -> SegmentsResponse:
    """Segmentação da base por recência, frequência e valor."""
    return SegmentsResponse.model_validate(await analytics.get_customer_segments(store.id))


# ---------------------------------------------------------------------------
# Auxiliares
# ---------------------------------------------------------------------------


async def _get_conversation(
    session: Any, store_id: uuid.UUID, conversation_id: uuid.UUID
) -> Conversation:
    """Carrega uma conversa garantindo o isolamento por loja."""
    conversation = await session.get(Conversation, conversation_id)
    if conversation is None or conversation.store_id != store_id:
        raise NotFoundError("Conversa", conversation_id)
    return conversation


async def _get_customer(session: Any, store_id: uuid.UUID, customer_id: uuid.UUID) -> Customer:
    """Carrega um cliente garantindo o isolamento por loja."""
    customer = await session.get(Customer, customer_id)
    if customer is None or customer.store_id != store_id:
        raise NotFoundError("Cliente", customer_id)
    return customer
