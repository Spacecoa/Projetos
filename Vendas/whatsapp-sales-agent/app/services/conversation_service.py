"""Orquestração da conversa: máquina de estados finita e pipeline de atendimento.

Este é o coração do agente. Cada mensagem recebida passa por:

1. identificação do cliente e da conversa (multi-tenant, por telefone);
2. análise determinística (intenção, entidades, sentimento);
3. verificação de escalonamento automático para humano;
4. ações automáticas de entrada do estado (buscar catálogo, calcular frete…);
5. chamada ao LLM com o contexto montado;
6. execução das ações solicitadas pelo modelo;
7. transição de estado validada pela FSM;
8. envio da resposta e persistência de tudo.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.core.exceptions import (
    AppException,
    InvalidStateTransitionError,
    OutOfStockError,
)
from app.core.logging import logger
from app.core.security import sanitize_user_input
from app.models.conversation import Conversation, empty_context
from app.models.customer import Customer
from app.models.message import Message
from app.models.order import Order
from app.models.store import Store
from app.prompts.response_parser import LLMResponse, build_fallback_response
from app.services.analytics_service import AnalyticsService
from app.services.catalog_service import CatalogService
from app.services.human_handoff_service import HumanHandoffService
from app.services.llm_service import LLMService
from app.services.nlp_utils import (
    ExtractedEntities,
    analyze_sentiment,
    classify_intent,
    extract_entities,
)
from app.services.order_service import OrderService
from app.services.shipping_service import ShippingService
from app.services.whatsapp_service import InboundMessage, WhatsAppService, build_product_buttons
from app.utils.constants import (
    ALLOWED_TRANSITIONS,
    BOT_RETURN_COMMAND,
    HISTORY_WINDOW,
    MAX_PRODUCTS_TO_SHOW,
    ConversationState,
    ConversationStatus,
    EventType,
    HandoffReason,
    Intent,
    MessageDirection,
    MessageType,
    OrderStatus,
    PaymentMethod,
)
from app.utils.helpers import parse_uuid


@dataclass(slots=True)
class ProcessResult:
    """Resultado do processamento de uma mensagem recebida."""

    conversation_id: uuid.UUID | None = None
    reply: str | None = None
    state: ConversationState | None = None
    intent: Intent | None = None
    sentiment: float | None = None
    handoff: bool = False
    sent: bool = False
    skipped_reason: str | None = None
    actions_executed: list[str] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "conversation_id": str(self.conversation_id) if self.conversation_id else None,
            "reply": self.reply,
            "state": self.state.value if self.state else None,
            "intent": self.intent.value if self.intent else None,
            "sentiment": self.sentiment,
            "handoff": self.handoff,
            "sent": self.sent,
            "skipped_reason": self.skipped_reason,
            "actions_executed": self.actions_executed,
            "metadata": self.metadata,
        }


class ConversationService:
    """Máquina de estados e pipeline de atendimento de uma conversa."""

    def __init__(
        self,
        session: AsyncSession,
        *,
        llm_service: LLMService | None = None,
        whatsapp_service: WhatsAppService | None = None,
        catalog_service: CatalogService | None = None,
        order_service: OrderService | None = None,
        handoff_service: HumanHandoffService | None = None,
        analytics_service: AnalyticsService | None = None,
        shipping_service: ShippingService | None = None,
    ) -> None:
        self.session = session
        self.llm = llm_service or LLMService()
        self.whatsapp = whatsapp_service or WhatsAppService()
        self.catalog = catalog_service or CatalogService(session)
        self.shipping = shipping_service or ShippingService()
        self.orders = order_service or OrderService(
            session, catalog_service=self.catalog, shipping_service=self.shipping
        )
        self.handoff = handoff_service or HumanHandoffService(session)
        self.analytics = analytics_service or AnalyticsService(session)

    # =======================================================================
    # FSM
    # =======================================================================

    @staticmethod
    def can_transition(current: ConversationState, target: ConversationState) -> bool:
        """Informa se uma transição de estado é permitida.

        ``HUMAN_HANDOFF`` é alcançável de qualquer estado — escalonamento não
        pode depender de onde a conversa estava.

        >>> ConversationService.can_transition(
        ...     ConversationState.GREETING, ConversationState.CHECKOUT
        ... )
        False
        """
        if target is ConversationState.HUMAN_HANDOFF:
            return True
        if current is target:
            return True
        return target in ALLOWED_TRANSITIONS.get(current, set())

    def transition(
        self, conversation: Conversation, target: ConversationState, *, strict: bool = True
    ) -> ConversationState:
        """Executa a transição de estado da conversa.

        Args:
            conversation: Conversa a transicionar.
            target: Estado desejado.
            strict: Se ``True``, transição inválida levanta exceção; se
                ``False``, a transição é ignorada e o estado atual é mantido.

        Returns:
            O estado resultante.

        Raises:
            InvalidStateTransitionError: Transição inválida em modo estrito.
        """
        current = conversation.current_state
        if not self.can_transition(current, target):
            if strict:
                raise InvalidStateTransitionError(current.value, target.value)
            logger.warning(
                "Transição inválida ignorada",
                conversation_id=str(conversation.id),
                current=current.value,
                target=target.value,
            )
            return current

        conversation.transition_to(target)
        logger.info(
            "Estado da conversa alterado",
            conversation_id=str(conversation.id),
            de=current.value,
            para=target.value,
        )
        return target

    # =======================================================================
    # Pipeline principal
    # =======================================================================

    async def process_inbound_message(self, store: Store, inbound: InboundMessage) -> ProcessResult:
        """Processa uma mensagem recebida de ponta a ponta.

        Args:
            store: Loja destinatária da mensagem.
            inbound: Mensagem normalizada vinda do webhook.

        Returns:
            :class:`ProcessResult` descrevendo o que foi feito.
        """
        customer = await self._get_or_create_customer(store, inbound)

        if customer.is_blocked:
            logger.info("Mensagem de cliente bloqueado ignorada", phone=inbound.phone)
            return ProcessResult(skipped_reason="customer_blocked")

        conversation = await self._get_or_create_conversation(store, customer, inbound)

        if await self._is_duplicate(conversation, inbound):
            return ProcessResult(
                conversation_id=conversation.id, skipped_reason="duplicate_message"
            )

        sanitized = sanitize_user_input(inbound.content)
        intent = classify_intent(sanitized)
        sentiment = analyze_sentiment(sanitized)
        entities = extract_entities(inbound.content)

        await self._persist_inbound(conversation, inbound, sanitized, intent, sentiment)
        await self.analytics.track_event(
            store_id=store.id,
            event_type=EventType.MESSAGE_RECEIVED,
            conversation_id=conversation.id,
            customer_id=customer.id,
            metadata={"intent": intent.value, "sentiment": sentiment},
        )

        self._update_sentiment_streak(conversation, sentiment)
        conversation.update_context(last_intent=intent.value)
        customer.touch()

        # Conversa em atendimento humano: o bot fica em silêncio até o /voltar.
        if not conversation.is_bot_active:
            logger.info(
                "Conversa em atendimento humano; bot silenciado",
                conversation_id=str(conversation.id),
            )
            await self.session.flush()
            return ProcessResult(
                conversation_id=conversation.id,
                state=conversation.current_state,
                intent=intent,
                sentiment=sentiment,
                handoff=True,
                skipped_reason="human_handoff_active",
            )

        # Escalonamento automático antes de gastar uma chamada de LLM.
        reason = await self.handoff.auto_escalation_check(
            conversation, sanitized, store=store, sentiment=sentiment
        )
        if reason is not None:
            return await self._escalate(store, conversation, customer, reason, intent, sentiment)

        await self.whatsapp.mark_as_read(inbound.phone, inbound.message_id)
        await self.whatsapp.typing_indicator(inbound.phone)

        try:
            return await self._run_agent_turn(
                store=store,
                conversation=conversation,
                customer=customer,
                message=sanitized,
                intent=intent,
                sentiment=sentiment,
                entities=entities,
            )
        except AppException as exc:
            logger.error(
                "Erro de aplicação ao processar turno",
                conversation_id=str(conversation.id),
                error=exc.message,
            )
            return await self._handle_turn_error(store, conversation, customer, exc.message)
        except Exception as exc:  # noqa: BLE001 - o cliente nunca fica sem resposta
            logger.exception(
                "Erro inesperado ao processar turno", conversation_id=str(conversation.id)
            )
            return await self._handle_turn_error(store, conversation, customer, str(exc))

    async def _run_agent_turn(
        self,
        *,
        store: Store,
        conversation: Conversation,
        customer: Customer,
        message: str,
        intent: Intent,
        sentiment: float,
        entities: ExtractedEntities,
    ) -> ProcessResult:
        """Executa uma rodada completa do agente."""
        # 1) Ações automáticas de entrada do estado corrente.
        state_context = await self._run_state_entry_actions(
            store=store,
            conversation=conversation,
            customer=customer,
            message=message,
            intent=intent,
            entities=entities,
        )

        catalog_products = state_context.pop("_products", [])
        catalog_context = await self.catalog.build_catalog_context(catalog_products)
        history = await self._build_history(conversation)

        is_open = store.is_open_at()

        # 2) Geração da resposta.
        response, llm_meta = await self.llm.generate_response(
            store=store,
            message=message,
            conversation_context=conversation.to_context(),
            catalog=catalog_context,
            history=history,
            customer_context=customer.to_context(),
            extra_context=state_context or None,
            state=conversation.current_state,
            is_open=is_open,
            next_opening=None if is_open else store.next_opening(),
        )

        # 3) Ações solicitadas pelo modelo.
        executed = await self._execute_actions(
            store=store,
            conversation=conversation,
            customer=customer,
            response=response,
            entities=entities,
            state_context=state_context,
        )

        # 4) Escalonamento pedido pelo próprio modelo.
        if response.human_handoff_needed:
            return await self._escalate(
                store,
                conversation,
                customer,
                HandoffReason.NOT_UNDERSTOOD,
                intent,
                sentiment,
                custom_message=response.message,
            )

        # 5) Transição de estado.
        target = response.state_transition or self._infer_transition(conversation, intent, response)
        if target is not None:
            self.transition(conversation, target, strict=False)

        self._update_understanding_counter(conversation, response)

        # 6) Envio e persistência.
        buttons = self._build_buttons(response, catalog_products)
        send_result = await self.whatsapp.send_text(
            conversation.phone, response.message, buttons=buttons
        )

        await self._persist_outbound(conversation, response, llm_meta, send_result.message_id)
        await self.analytics.track_event(
            store_id=store.id,
            event_type=EventType.MESSAGE_SENT,
            conversation_id=conversation.id,
            customer_id=customer.id,
            metadata={
                "model": llm_meta.get("model"),
                "response_time_ms": llm_meta.get("response_time_ms"),
                "fallback": llm_meta.get("fallback"),
            },
        )

        # 7) Ações automáticas de saída do novo estado.
        await self._run_state_exit_actions(store, conversation, customer)

        await self.session.flush()

        return ProcessResult(
            conversation_id=conversation.id,
            reply=response.message,
            state=conversation.current_state,
            intent=intent,
            sentiment=sentiment,
            handoff=False,
            sent=send_result.success,
            actions_executed=executed,
            metadata=llm_meta,
        )

    # =======================================================================
    # Ações automáticas por estado
    # =======================================================================

    async def _run_state_entry_actions(
        self,
        *,
        store: Store,
        conversation: Conversation,
        customer: Customer,
        message: str,
        intent: Intent,
        entities: ExtractedEntities,
    ) -> dict[str, Any]:
        """Prepara o contexto necessário para o estado atual.

        Returns:
            Contexto extra para o prompt; a chave privada ``_products`` traz os
            produtos selecionados e é removida antes do envio ao modelo.
        """
        context: dict[str, Any] = {}
        state = conversation.current_state

        if state in {
            ConversationState.GREETING,
            ConversationState.NEED_IDENTIFICATION,
            ConversationState.PRESENTING_OPTIONS,
            ConversationState.ANSWERING_QUESTIONS,
        }:
            products = await self._search_relevant_products(store, customer, message, entities)
            context["_products"] = products
            if products:
                await self._track_product_views(store, conversation, customer, products)

        elif state is ConversationState.CART_REVIEW:
            context["_products"] = []
            context["carrinho_detalhado"] = conversation.cart_items
            context["subtotal"] = float(conversation.cart_total)
            if conversation.cart_items:
                related = await self.catalog.get_related_products(
                    store.id,
                    uuid.UUID(conversation.cart_items[0]["product_id"]),
                    limit=2,
                )
                context["sugestoes_complementares"] = [item.to_context() for item in related]

        elif state is ConversationState.CHECKOUT:
            context["_products"] = []
            shipping_context = await self._prepare_checkout(store, conversation, customer, entities)
            context.update(shipping_context)

        elif state is ConversationState.PAYMENT_PENDING:
            context["_products"] = []
            order = await self.orders.get_active_order(store.id, conversation.id)
            if order is not None:
                context["pedido"] = order.to_context()
                context["pagamento_expirado"] = order.payment_expired

        elif state in {ConversationState.ORDER_CONFIRMED, ConversationState.POST_SALE}:
            context["_products"] = []
            recent = await self.orders.get_customer_orders(store.id, customer.id, limit=3)
            context["pedidos_recentes"] = [order.to_context() for order in recent]

        else:
            context["_products"] = []

        if intent is Intent.RASTREIO:
            context["rastreio"] = await self._build_tracking_context(store, customer)

        return context

    async def _run_state_exit_actions(
        self, store: Store, conversation: Conversation, customer: Customer
    ) -> None:
        """Efeitos colaterais disparados ao chegar em determinados estados."""
        state = conversation.current_state

        if state is ConversationState.ORDER_CONFIRMED:
            order = await self.orders.get_active_order(store.id, conversation.id)
            if order is not None:
                await self._notify_admin_new_order(store, order, customer)
                self.transition(conversation, ConversationState.POST_SALE, strict=False)

        elif state is ConversationState.PAYMENT_PENDING:
            order = await self.orders.get_active_order(store.id, conversation.id)
            if order is not None and order.payment_expires_at is not None:
                self._schedule_payment_reminder(order)

    async def _search_relevant_products(
        self,
        store: Store,
        customer: Customer,
        message: str,
        entities: ExtractedEntities,
    ) -> list[Any]:
        """Seleciona os produtos que entram no contexto do LLM.

        A busca vai do mais específico ao mais genérico: termos extraídos →
        mensagem completa → recomendação personalizada.
        """
        query = " ".join(entities.product_terms) if entities.product_terms else message

        products = await self.catalog.search_products(
            store.id,
            query=query,
            attributes=entities.attributes or None,
            limit=MAX_PRODUCTS_TO_SHOW,
        )
        if products:
            return products

        # Sem resultado com as variações pedidas, tenta sem elas: é melhor
        # mostrar o produto certo em outra cor do que não mostrar nada.
        if entities.attributes:
            products = await self.catalog.search_products(
                store.id, query=query, limit=MAX_PRODUCTS_TO_SHOW
            )
            if products:
                return products

        return await self.catalog.get_featured_for_customer(
            store.id, customer, limit=MAX_PRODUCTS_TO_SHOW
        )

    async def _prepare_checkout(
        self,
        store: Store,
        conversation: Conversation,
        customer: Customer,
        entities: ExtractedEntities,
    ) -> dict[str, Any]:
        """Monta o contexto de checkout, calculando o frete quando possível."""
        context: dict[str, Any] = {
            "formas_pagamento": store.enabled_payment_methods,
            "endereco_cadastrado": bool(customer.address),
        }

        zipcode = entities.cep or (customer.address or {}).get("zipcode")
        if not zipcode:
            context["falta_cep"] = True
            return context

        items = conversation.cart_items
        if not items:
            context["carrinho_vazio"] = True
            return context

        try:
            options = await self.shipping.calculate_shipping(
                store=store,
                destination_zipcode=str(zipcode),
                items=items,
                subtotal=conversation.cart_total,
            )
        except AppException as exc:
            logger.warning("Falha ao calcular frete no checkout", error=exc.message)
            context["erro_frete"] = exc.message
            return context

        context["opcoes_frete"] = [option.to_dict() for option in options]
        context["frete_formatado"] = self.shipping.format_shipping_options(
            options, currency=store.currency
        )
        conversation.update_context(
            shipping={"zipcode": zipcode, "options": context["opcoes_frete"]}
        )
        return context

    async def _build_tracking_context(self, store: Store, customer: Customer) -> dict[str, Any]:
        """Situação de rastreio dos pedidos recentes do cliente."""
        orders = await self.orders.get_customer_orders(store.id, customer.id, limit=3)
        tracked: list[dict[str, Any]] = []

        for order in orders:
            entry: dict[str, Any] = {
                "numero": order.formatted_number,
                "status": order.status.value,
            }
            if order.tracking_code:
                info = await self.shipping.get_tracking_info(order.tracking_code)
                entry.update(
                    {
                        "codigo": info.code,
                        "situacao": info.status,
                        "entregue": info.delivered,
                        "url": info.url,
                    }
                )
            tracked.append(entry)
        return {"pedidos": tracked}

    # =======================================================================
    # Execução das ações do LLM
    # =======================================================================

    async def _execute_actions(
        self,
        *,
        store: Store,
        conversation: Conversation,
        customer: Customer,
        response: LLMResponse,
        entities: ExtractedEntities,
        state_context: dict[str, Any],
    ) -> list[str]:
        """Executa as ações pedidas pelo modelo.

        Falhas individuais são registradas e anexadas ao contexto, mas não
        interrompem o turno — a mensagem ao cliente já foi decidida.

        Returns:
            Lista das ações efetivamente executadas.
        """
        executed: list[str] = []

        for action in response.actions:
            try:
                if action == "add_to_cart":
                    if await self._action_add_to_cart(
                        store, conversation, customer, response, entities
                    ):
                        executed.append(action)

                elif action in {"remove_from_cart", "clear_cart"}:
                    self._action_remove_from_cart(
                        conversation, response, clear_all=action == "clear_cart"
                    )
                    executed.append(action)

                elif action == "create_order":
                    if await self._action_create_order(store, conversation, customer):
                        executed.append(action)

                elif action == "create_payment":
                    if await self._action_create_payment(store, conversation, customer):
                        executed.append(action)

                elif action == "check_payment":
                    if await self._action_check_payment(store, conversation):
                        executed.append(action)

                elif action == "calculate_shipping":
                    executed.append(action)  # já resolvido em _prepare_checkout

                elif action in {
                    "search_catalog",
                    "show_products",
                    "request_address",
                    "track_order",
                }:
                    executed.append(action)  # informativos, sem efeito colateral

            except OutOfStockError as exc:
                logger.warning("Ação recusada por estoque", action=action, error=exc.message)
                state_context["erro_estoque"] = exc.message
            except AppException as exc:
                logger.error("Falha ao executar ação do LLM", action=action, error=exc.message)
                state_context[f"erro_{action}"] = exc.message
            except Exception as exc:  # noqa: BLE001 - ação nunca derruba o turno
                logger.exception("Erro inesperado em ação do LLM", action=action)
                state_context[f"erro_{action}"] = str(exc)

        return executed

    async def _action_add_to_cart(
        self,
        store: Store,
        conversation: Conversation,
        customer: Customer,
        response: LLMResponse,
        entities: ExtractedEntities,
    ) -> bool:
        """Adiciona ao carrinho os produtos indicados pelo modelo."""
        product_ids = response.products_to_show or (
            conversation.context.get("shown_product_ids", [])[:1]
        )
        if not product_ids:
            logger.warning("add_to_cart sem produto identificado")
            return False

        quantity = entities.quantity or 1
        attributes = entities.attributes
        items = conversation.cart_items
        added = False

        for raw_id in product_ids[:1]:  # um item por turno mantém a conversa clara
            product_id = parse_uuid(raw_id)
            if product_id is None:
                continue

            product = await self.catalog.get_product_by_id(store.id, product_id)
            if product is None:
                continue

            available, reason = await self.catalog.check_stock(
                store.id, product.id, quantity=quantity, attributes=attributes
            )
            if not available:
                raise OutOfStockError(
                    product.name, requested=quantity, available=product.available_quantity
                )

            existing = next(
                (
                    item
                    for item in items
                    if item["product_id"] == str(product.id)
                    and (item.get("attributes") or {}) == attributes
                ),
                None,
            )
            if existing:
                existing["quantity"] += quantity
            else:
                items.append(
                    {
                        "product_id": str(product.id),
                        "name": product.name,
                        "sku": product.sku,
                        "quantity": quantity,
                        "unit_price": float(product.sale_price),
                        "attributes": attributes,
                        "weight_grams": product.weight_grams or 0,
                        "dimensions": product.dimensions or {},
                    }
                )
            added = True

            await self.analytics.track_event(
                store_id=store.id,
                event_type=EventType.ADDED_TO_CART,
                conversation_id=conversation.id,
                customer_id=customer.id,
                product_id=product.id,
                value=Decimal(str(product.sale_price)) * quantity,
                metadata={"quantity": quantity, "attributes": attributes},
            )

        if added:
            conversation.set_cart(items)
        return added

    def _action_remove_from_cart(
        self, conversation: Conversation, response: LLMResponse, *, clear_all: bool
    ) -> None:
        """Remove itens do carrinho."""
        if clear_all:
            conversation.clear_cart()
            return

        targets = set(response.products_to_show or [])
        if not targets:
            items = conversation.cart_items[:-1]
        else:
            items = [item for item in conversation.cart_items if item["product_id"] not in targets]
        conversation.set_cart(items)

    async def _action_create_order(
        self, store: Store, conversation: Conversation, customer: Customer
    ) -> bool:
        """Cria ou atualiza o pedido a partir do carrinho."""
        if conversation.cart_is_empty:
            return False

        order = await self.orders.get_active_order(store.id, conversation.id)
        if order is None:
            order = await self.orders.create_draft_order(
                store_id=store.id, customer=customer, conversation=conversation
            )
        else:
            order.items = [OrderService._normalize_item(item) for item in conversation.cart_items]
            order.recalculate_totals()

        shipping = (conversation.context or {}).get("shipping") or {}
        selected = shipping.get("selected")
        if selected:
            order.shipping_cost = Decimal(str(selected.get("price", 0)))
            order.recalculate_totals()

        await self.analytics.track_event(
            store_id=store.id,
            event_type=EventType.CHECKOUT_STARTED,
            conversation_id=conversation.id,
            customer_id=customer.id,
            order_id=order.id,
            value=order.total,
        )
        await self.session.flush()
        return True

    async def _action_create_payment(
        self, store: Store, conversation: Conversation, customer: Customer
    ) -> bool:
        """Confirma o pedido e gera a cobrança."""
        from app.services.payment_service import PaymentService

        order = await self.orders.get_active_order(store.id, conversation.id)
        if order is None:
            order = await self.orders.create_draft_order(
                store_id=store.id, customer=customer, conversation=conversation
            )

        if order.payment_method is None:
            default_method = (
                PaymentMethod.PIX
                if "pix" in store.enabled_payment_methods
                else (
                    PaymentMethod(store.enabled_payment_methods[0])
                    if store.enabled_payment_methods
                    else PaymentMethod.PIX
                )
            )
            await self.orders.set_payment_method(order, default_method, store=store)

        if order.status is not OrderStatus.PENDING_PAYMENT:
            await self.orders.confirm_order(order)

        async with PaymentService() as payments:
            if order.payment_method is PaymentMethod.PIX:
                result = await payments.create_pix_payment(
                    order,
                    payer_email=customer.email,
                    payer_name=customer.name,
                    payer_cpf=customer.cpf,
                )
            elif order.payment_method is PaymentMethod.BOLETO:
                result = await payments.create_boleto_payment(
                    order,
                    payer_email=customer.email,
                    payer_name=customer.name,
                    payer_cpf=customer.cpf,
                    address=order.shipping_address,
                )
            else:
                logger.info(
                    "Forma de pagamento exige link externo",
                    method=order.payment_method.value if order.payment_method else None,
                )
                return False

        if not result.success:
            logger.error(
                "Falha ao gerar cobrança", order=order.formatted_number, error=result.error
            )
            return False

        order.payment_external_id = result.external_id
        order.payment_status = result.status
        order.payment_url = result.payment_url
        order.payment_qr_code = result.qr_code
        order.payment_qr_code_base64 = result.qr_code_base64
        order.payment_barcode = result.barcode
        order.payment_expires_at = result.expires_at
        await self.session.flush()

        await self.analytics.track_event(
            store_id=store.id,
            event_type=EventType.PAYMENT_INITIATED,
            conversation_id=conversation.id,
            customer_id=customer.id,
            order_id=order.id,
            value=order.total,
            metadata={"method": order.payment_method.value if order.payment_method else None},
        )

        # A cobrança vai em mensagem separada: o Pix copia-e-cola precisa
        # ficar sozinho para o cliente conseguir copiar.
        if order.payment_method is PaymentMethod.PIX:
            body = PaymentService.format_pix_message(result, order.formatted_number)
        else:
            body = PaymentService.format_boleto_message(result, order.formatted_number)
        await self.whatsapp.send_text(conversation.phone, body)

        self.transition(conversation, ConversationState.PAYMENT_PENDING, strict=False)
        return True

    async def _action_check_payment(self, store: Store, conversation: Conversation) -> bool:
        """Consulta o provedor e atualiza o pedido se o pagamento caiu."""
        from app.services.payment_service import PaymentService

        order = await self.orders.get_active_order(store.id, conversation.id)
        if order is None or not order.payment_external_id:
            return False

        async with PaymentService() as payments:
            result = await payments.check_payment_status(order.payment_external_id)

        if result.success and result.status.value == "approved":
            await self.orders.mark_as_paid(order)
            self.transition(conversation, ConversationState.ORDER_CONFIRMED, strict=False)
            await self.analytics.track_event(
                store_id=store.id,
                event_type=EventType.ORDER_PLACED,
                conversation_id=conversation.id,
                customer_id=order.customer_id,
                order_id=order.id,
                value=order.total,
            )
        return True

    # =======================================================================
    # Escalonamento e erros
    # =======================================================================

    async def _escalate(
        self,
        store: Store,
        conversation: Conversation,
        customer: Customer,
        reason: HandoffReason,
        intent: Intent,
        sentiment: float,
        *,
        custom_message: str | None = None,
    ) -> ProcessResult:
        """Escala a conversa para atendimento humano e avisa o cliente."""
        request = await self.handoff.request_handoff(conversation, reason=reason)
        await self.handoff.notify_team(request, conversation=conversation, store=store)

        message = custom_message or HumanHandoffService.build_handoff_message(
            reason, agent_name="nossa equipe"
        )
        send_result = await self.whatsapp.send_text(conversation.phone, message)

        await self._persist_outbound(
            conversation,
            LLMResponse(message=message, human_handoff_needed=True),
            {"model": "handoff", "response_time_ms": 0},
            send_result.message_id,
        )
        await self.session.flush()

        return ProcessResult(
            conversation_id=conversation.id,
            reply=message,
            state=conversation.current_state,
            intent=intent,
            sentiment=sentiment,
            handoff=True,
            sent=send_result.success,
            metadata={"reason": reason.value, "handoff_id": str(request.id)},
        )

    async def _handle_turn_error(
        self, store: Store, conversation: Conversation, customer: Customer, error: str
    ) -> ProcessResult:
        """Responde ao cliente e escala quando o turno falha."""
        await self.analytics.track_event(
            store_id=store.id,
            event_type=EventType.ERROR,
            conversation_id=conversation.id,
            customer_id=customer.id,
            metadata={"error": error[:500]},
        )

        fallback = build_fallback_response(conversation.current_state, handoff=True)
        request = await self.handoff.request_handoff(
            conversation, reason=HandoffReason.SYSTEM_ERROR, detail=error[:500]
        )
        await self.handoff.notify_team(request, conversation=conversation, store=store)

        send_result = await self.whatsapp.send_text(conversation.phone, fallback.message)
        await self._persist_outbound(
            conversation,
            fallback,
            {"model": "fallback", "response_time_ms": 0},
            send_result.message_id,
        )
        await self.session.flush()

        return ProcessResult(
            conversation_id=conversation.id,
            reply=fallback.message,
            state=conversation.current_state,
            handoff=True,
            sent=send_result.success,
            metadata={"error": error[:200]},
        )

    # =======================================================================
    # Persistência e contexto
    # =======================================================================

    async def _get_or_create_customer(self, store: Store, inbound: InboundMessage) -> Customer:
        """Localiza o cliente pelo telefone dentro da loja, criando se preciso."""
        result = await self.session.execute(
            select(Customer).where(Customer.store_id == store.id, Customer.phone == inbound.phone)
        )
        customer = result.scalar_one_or_none()

        if customer is None:
            customer = Customer(
                store_id=store.id,
                phone=inbound.phone,
                name=inbound.push_name,
            )
            self.session.add(customer)
            await self.session.flush()
            logger.info("Novo cliente cadastrado", store_id=str(store.id), phone=inbound.phone)
        elif inbound.push_name and not customer.name:
            customer.name = inbound.push_name

        return customer

    async def _get_or_create_conversation(
        self, store: Store, customer: Customer, inbound: InboundMessage
    ) -> Conversation:
        """Recupera a conversa ativa do cliente ou inicia uma nova."""
        result = await self.session.execute(
            select(Conversation)
            .where(
                Conversation.store_id == store.id,
                Conversation.phone == inbound.phone,
                Conversation.status.in_(
                    [
                        ConversationStatus.ACTIVE,
                        ConversationStatus.WAITING_HUMAN,
                        ConversationStatus.PAUSED,
                    ]
                ),
            )
            .order_by(Conversation.last_message_at.desc())
            .limit(1)
        )
        conversation = result.scalar_one_or_none()

        if conversation is None:
            conversation = Conversation(
                store_id=store.id,
                customer_id=customer.id,
                phone=inbound.phone,
                status=ConversationStatus.ACTIVE,
                current_state=ConversationState.GREETING,
                context=empty_context(),
            )
            self.session.add(conversation)
            await self.session.flush()
            logger.info(
                "Nova conversa iniciada",
                conversation_id=str(conversation.id),
                phone=inbound.phone,
            )
        elif conversation.customer_id is None:
            conversation.customer_id = customer.id

        return conversation

    async def _is_duplicate(self, conversation: Conversation, inbound: InboundMessage) -> bool:
        """Detecta reentrega do mesmo webhook (os provedores repetem eventos)."""
        if not inbound.message_id:
            return False
        result = await self.session.execute(
            select(Message.id).where(
                Message.conversation_id == conversation.id,
                Message.external_id == inbound.message_id,
            )
        )
        if result.scalar_one_or_none() is not None:
            logger.info("Mensagem duplicada descartada", message_id=inbound.message_id)
            return True
        return False

    async def _persist_inbound(
        self,
        conversation: Conversation,
        inbound: InboundMessage,
        sanitized: str,
        intent: Intent,
        sentiment: float,
    ) -> Message:
        """Grava a mensagem recebida."""
        message = Message(
            conversation_id=conversation.id,
            store_id=conversation.store_id,
            direction=MessageDirection.INBOUND,
            content=sanitized,
            message_type=inbound.message_type,
            external_id=inbound.message_id or None,
            message_metadata={
                "push_name": inbound.push_name,
                "media_url": inbound.media_url,
                "original_length": len(inbound.content),
            },
            detected_intent=intent,
            sentiment_score=sentiment,
            is_from_bot=False,
        )
        self.session.add(message)

        conversation.message_count += 1
        conversation.last_message_at = datetime.now(UTC)
        await self.session.flush()
        return message

    async def _persist_outbound(
        self,
        conversation: Conversation,
        response: LLMResponse,
        llm_meta: dict[str, Any],
        external_id: str | None,
    ) -> Message:
        """Grava a mensagem enviada com os metadados do LLM."""
        message = Message(
            conversation_id=conversation.id,
            store_id=conversation.store_id,
            direction=MessageDirection.OUTBOUND,
            content=response.message,
            message_type=MessageType.TEXT,
            external_id=external_id,
            message_metadata={
                "actions": response.actions,
                "products_shown": response.products_to_show,
                "urgency": response.urgency_level,
                "fallback": response.from_fallback,
            },
            llm_response_time_ms=llm_meta.get("response_time_ms"),
            llm_model=llm_meta.get("model"),
            llm_tokens_used=llm_meta.get("tokens"),
            is_from_bot=True,
        )
        self.session.add(message)

        conversation.message_count += 1
        conversation.bot_message_count += 1
        conversation.last_message_at = datetime.now(UTC)

        if response.products_to_show:
            shown = list((conversation.context or {}).get("shown_product_ids", []))
            for product_id in response.products_to_show:
                if product_id not in shown:
                    shown.append(product_id)
            conversation.update_context(shown_product_ids=shown[-20:])

        await self.session.flush()
        return message

    async def _build_history(self, conversation: Conversation) -> list[dict[str, str]]:
        """Últimas mensagens da conversa no formato de chat do LLM."""
        result = await self.session.execute(
            select(Message)
            .where(Message.conversation_id == conversation.id)
            .order_by(Message.created_at.desc())
            .limit(HISTORY_WINDOW)
        )
        messages = list(reversed(result.scalars().all()))
        return [message.to_llm_message() for message in messages]

    async def _track_product_views(
        self,
        store: Store,
        conversation: Conversation,
        customer: Customer,
        products: list[Any],
    ) -> None:
        """Registra a visualização dos produtos apresentados."""
        for product in products:
            await self.analytics.track_event(
                store_id=store.id,
                event_type=EventType.PRODUCT_VIEWED,
                conversation_id=conversation.id,
                customer_id=customer.id,
                product_id=product.id,
                metadata={"name": product.name},
            )

    # =======================================================================
    # Auxiliares
    # =======================================================================

    def _infer_transition(
        self, conversation: Conversation, intent: Intent, response: LLMResponse
    ) -> ConversationState | None:
        """Deduz a próxima etapa quando o modelo não indica transição.

        O objetivo é não deixar a conversa presa: a FSM sempre avança se houver
        sinal claro de intenção.
        """
        state = conversation.current_state

        if state is ConversationState.GREETING:
            return ConversationState.NEED_IDENTIFICATION

        if state is ConversationState.NEED_IDENTIFICATION and response.products_to_show:
            return ConversationState.PRESENTING_OPTIONS

        if state is ConversationState.PRESENTING_OPTIONS:
            if response.has_action("add_to_cart") or not conversation.cart_is_empty:
                return ConversationState.CART_REVIEW
            if intent is Intent.DUVIDA:
                return ConversationState.ANSWERING_QUESTIONS

        if state is ConversationState.ANSWERING_QUESTIONS and not conversation.cart_is_empty:
            return ConversationState.CART_REVIEW

        if state is ConversationState.CART_REVIEW and response.has_action("create_order"):
            return ConversationState.CHECKOUT

        if state is ConversationState.CHECKOUT and response.has_action("create_payment"):
            return ConversationState.PAYMENT_PENDING

        return None

    @staticmethod
    def _build_buttons(response: LLMResponse, products: list[Any]) -> list[dict[str, str]] | None:
        """Monta botões de resposta rápida quando há produtos a escolher."""
        if not response.products_to_show or len(response.products_to_show) < 2:
            return None
        shown = {str(product.id): product for product in products}
        selected = [
            {"id": str(product_id), "nome": shown[product_id].name}
            for product_id in response.products_to_show
            if product_id in shown
        ]
        return build_product_buttons(selected) if len(selected) >= 2 else None

    def _update_sentiment_streak(self, conversation: Conversation, sentiment: float) -> None:
        """Mantém o contador de mensagens negativas consecutivas."""
        streak = conversation.negative_sentiment_streak
        conversation.update_context(
            negative_sentiment_streak=streak + 1 if sentiment <= -0.3 else 0
        )

    def _update_understanding_counter(
        self, conversation: Conversation, response: LLMResponse
    ) -> None:
        """Conta as rodadas seguidas em que o agente não compreendeu o cliente."""
        failures = conversation.understanding_failures
        if response.from_fallback or response.questions_to_ask:
            conversation.update_context(understanding_failures=failures + 1)
        else:
            conversation.update_context(understanding_failures=0)

    async def _notify_admin_new_order(self, store: Store, order: Order, customer: Customer) -> None:
        """Enfileira o aviso de novo pedido para a equipe da loja."""
        try:
            from app.tasks.celery_tasks import notify_new_order_task

            notify_new_order_task.delay(
                {
                    "store_id": str(store.id),
                    "store_name": store.name,
                    "order_id": str(order.id),
                    "order_number": order.formatted_number,
                    "total": float(order.total),
                    "customer_name": customer.name or customer.phone,
                    "items": len(order.item_list),
                }
            )
        except Exception as exc:  # noqa: BLE001 - broker indisponível
            logger.error("Falha ao notificar novo pedido", error=str(exc))

    @staticmethod
    def _schedule_payment_reminder(order: Order) -> None:
        """Agenda o lembrete de pagamento pendente."""
        try:
            from app.tasks.celery_tasks import send_payment_reminder_task

            send_payment_reminder_task.apply_async(
                args=[str(order.id)], countdown=settings.payment_reminder_minutes * 60
            )
        except Exception as exc:  # noqa: BLE001 - broker indisponível
            logger.error("Falha ao agendar lembrete de pagamento", error=str(exc))

    # =======================================================================
    # Operações administrativas
    # =======================================================================

    async def return_to_bot(self, conversation: Conversation) -> Conversation:
        """Devolve a conversa ao bot (comando ``/voltar`` do painel)."""
        conversation.transition_to(ConversationState.GREETING)
        conversation.status = ConversationStatus.ACTIVE
        conversation.assigned_human_id = None
        conversation.handoff_reason = None
        conversation.bot_message_count = 0
        conversation.update_context(understanding_failures=0, negative_sentiment_streak=0)
        await self.session.flush()

        logger.info(
            "Conversa devolvida ao bot",
            conversation_id=str(conversation.id),
            command=BOT_RETURN_COMMAND,
        )
        return conversation

    async def close_conversation(
        self, conversation: Conversation, *, satisfaction: float | None = None
    ) -> Conversation:
        """Encerra a conversa e libera as reservas de estoque pendentes."""
        conversation.status = ConversationStatus.CLOSED
        conversation.closed_at = datetime.now(UTC)
        if satisfaction is not None:
            conversation.satisfaction_score = satisfaction

        await self.catalog.release_conversation_reservations(conversation.id)
        await self.session.flush()
        return conversation

    async def send_manual_message(
        self, conversation: Conversation, text: str, *, user_id: uuid.UUID | None = None
    ) -> bool:
        """Envia uma mensagem escrita por um atendente humano.

        Returns:
            ``True`` se o provedor aceitou o envio.
        """
        result = await self.whatsapp.send_text(conversation.phone, text)

        message = Message(
            conversation_id=conversation.id,
            store_id=conversation.store_id,
            direction=MessageDirection.OUTBOUND,
            content=text,
            message_type=MessageType.TEXT,
            external_id=result.message_id,
            message_metadata={"sent_by": str(user_id) if user_id else "admin"},
            is_from_bot=False,
        )
        self.session.add(message)
        conversation.message_count += 1
        conversation.last_message_at = datetime.now(UTC)
        await self.session.flush()

        return result.success
