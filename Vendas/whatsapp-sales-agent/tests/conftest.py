"""Fixtures compartilhadas da suíte de testes.

As variáveis de ambiente são definidas *antes* de qualquer import da aplicação:
``app.config`` valida a configuração no momento do import e um ambiente
incompleto abortaria a coleta dos testes.
"""

from __future__ import annotations

import base64
import os
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

os.environ.setdefault("ENVIRONMENT", "test")
os.environ.setdefault("DEBUG", "false")
os.environ.setdefault("SECRET_KEY", "chave-de-teste-com-mais-de-32-caracteres-aqui")
os.environ.setdefault("JWT_SECRET", "jwt-de-teste-com-mais-de-32-caracteres-aqui!")
os.environ.setdefault("ENCRYPTION_KEY", base64.b64encode(b"0" * 32).decode())
os.environ.setdefault("OPENAI_API_KEY", "sk-test")
os.environ.setdefault("REDIS_URL", "redis://localhost:6379/15")
os.environ.setdefault(
    "DATABASE_URL",
    os.environ.get("TEST_DATABASE_URL", "sqlite+aiosqlite:///:memory:"),
)

import pytest  # noqa: E402
from sqlalchemy.ext.asyncio import (  # noqa: E402
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import StaticPool  # noqa: E402

from app.core.security import hash_password  # noqa: E402
from app.models import (  # noqa: E402
    Base,
    Conversation,
    Coupon,
    Customer,
    Order,
    Product,
    Store,
    User,
)
from app.services.whatsapp_service import InboundMessage, SendResult  # noqa: E402
from app.utils.constants import (  # noqa: E402
    ConversationState,
    ConversationStatus,
    MessageType,
    OrderStatus,
    RetailType,
    StockStatus,
    ToneOfVoice,
    UserRole,
)

#: URL usada pelos testes; SQLite em memória por padrão.
TEST_DATABASE_URL = os.environ["DATABASE_URL"]
IS_SQLITE = TEST_DATABASE_URL.startswith("sqlite")


# ---------------------------------------------------------------------------
# Banco de dados
# ---------------------------------------------------------------------------


@pytest.fixture(scope="session")
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture
async def engine() -> AsyncIterator[Any]:
    """Engine isolado por teste, com o schema recriado do zero."""
    kwargs: dict[str, Any] = {"echo": False}
    if IS_SQLITE:
        # StaticPool mantém a mesma conexão — sem isso o banco em memória
        # some entre checkouts do pool.
        kwargs.update(poolclass=StaticPool, connect_args={"check_same_thread": False})

    test_engine = create_async_engine(TEST_DATABASE_URL, **kwargs)

    async with test_engine.begin() as connection:
        await connection.run_sync(Base.metadata.drop_all)
        await connection.run_sync(Base.metadata.create_all)

    yield test_engine

    async with test_engine.begin() as connection:
        await connection.run_sync(Base.metadata.drop_all)
    await test_engine.dispose()


@pytest.fixture
async def db_session(engine: Any) -> AsyncIterator[AsyncSession]:
    """Sessão de banco para um teste."""
    factory = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)
    async with factory() as session:
        yield session
        await session.rollback()


# ---------------------------------------------------------------------------
# Dublês de serviços externos
# ---------------------------------------------------------------------------


class FakeRedis:
    """Redis em memória cobrindo as operações usadas pela aplicação."""

    def __init__(self) -> None:
        self.store: dict[str, str] = {}
        self.counters: dict[str, int] = {}

    async def get(self, key: str) -> str | None:
        return self.store.get(key)

    async def set(self, key: str, value: str, **_kwargs: Any) -> bool:
        self.store[key] = value
        return True

    async def setex(self, key: str, _ttl: int, value: str) -> bool:
        self.store[key] = value
        return True

    async def delete(self, *keys: str) -> int:
        removed = 0
        for key in keys:
            removed += int(self.store.pop(key, None) is not None)
            self.counters.pop(key, None)
        return removed

    async def incr(self, key: str) -> int:
        self.counters[key] = self.counters.get(key, 0) + 1
        return self.counters[key]

    async def expire(self, _key: str, _seconds: int) -> bool:
        return True

    async def ttl(self, _key: str) -> int:
        return 60

    async def eval(self, _script: str, _numkeys: int, key: str, *_args: Any) -> list[int]:
        """Emula o script Lua do rate limiter."""
        count = await self.incr(key)
        return [count, 60]

    async def ping(self) -> bool:
        return True

    async def aclose(self) -> None:
        self.store.clear()
        self.counters.clear()


@pytest.fixture
def fake_redis() -> FakeRedis:
    """Cliente Redis falso."""
    return FakeRedis()


class FakeWhatsApp:
    """Serviço de WhatsApp falso que apenas registra o que seria enviado."""

    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []
        self.read: list[str] = []
        self.typing: list[str] = []
        self.should_fail = False

    async def send_text(self, phone: str, text: str, **kwargs: Any) -> SendResult:
        if self.should_fail:
            return SendResult(success=False, error="falha simulada")
        self.sent.append({"phone": phone, "text": text, **kwargs})
        return SendResult(success=True, message_id=f"msg-{len(self.sent)}")

    async def send_media(self, phone: str, media_url: str, **kwargs: Any) -> SendResult:
        self.sent.append({"phone": phone, "media": media_url, **kwargs})
        return SendResult(success=True, message_id=f"media-{len(self.sent)}")

    async def send_location(self, phone: str, *_args: Any, **_kwargs: Any) -> SendResult:
        self.sent.append({"phone": phone, "location": True})
        return SendResult(success=True)

    async def mark_as_read(self, phone: str, message_id: str) -> bool:
        self.read.append(message_id)
        return True

    async def typing_indicator(self, phone: str, **_kwargs: Any) -> bool:
        self.typing.append(phone)
        return True

    async def aclose(self) -> None:
        return None

    @property
    def last_message(self) -> str:
        return self.sent[-1]["text"] if self.sent else ""


@pytest.fixture
def fake_whatsapp() -> FakeWhatsApp:
    """Serviço de WhatsApp falso."""
    return FakeWhatsApp()


class FakeCompletion:
    """Resposta mínima compatível com o SDK da OpenAI."""

    def __init__(self, content: str, tokens: int = 120) -> None:
        message = type("Message", (), {"content": content})()
        choice = type("Choice", (), {"message": message})()
        self.choices = [choice]
        self.usage = type("Usage", (), {"total_tokens": tokens})()


class FakeOpenAI:
    """Cliente OpenAI falso com respostas programáveis."""

    def __init__(self, responses: list[str] | None = None) -> None:
        self.responses = responses or []
        self.calls: list[dict[str, Any]] = []
        self.error: Exception | None = None
        self.default_response = (
            '{"message": "Como posso te ajudar?", "actions": [], '
            '"products_to_show": [], "questions_to_ask": [], '
            '"state_transition": null, "human_handoff_needed": false, '
            '"urgency_level": "normal"}'
        )

        outer = self

        class Completions:
            async def create(self, **kwargs: Any) -> FakeCompletion:
                outer.calls.append(kwargs)
                if outer.error is not None:
                    raise outer.error
                if outer.responses:
                    return FakeCompletion(outer.responses.pop(0))
                return FakeCompletion(outer.default_response)

        class Chat:
            completions = Completions()

        self.chat = Chat()

    def queue(self, *responses: str) -> None:
        """Programa as próximas respostas do modelo."""
        self.responses.extend(responses)


@pytest.fixture
def fake_openai() -> FakeOpenAI:
    """Cliente OpenAI falso."""
    return FakeOpenAI()


# ---------------------------------------------------------------------------
# Dados de domínio
# ---------------------------------------------------------------------------


@pytest.fixture
async def store(db_session: AsyncSession) -> Store:
    """Loja de teste com configuração completa."""
    instance = Store(
        name="Loja Teste",
        slug=f"loja-teste-{uuid.uuid4().hex[:6]}",
        agent_name="Sofia",
        retail_type=RetailType.FASHION,
        target_audience="mulheres de 25 a 40 anos",
        tone_of_voice=ToneOfVoice.FRIENDLY,
        differentiator="entrega em 24h na capital",
        exchange_policy="Trocas em até 30 dias.",
        payment_methods={"pix": True, "credit_card": True, "boleto": True, "max_installments": 6},
        shipping_rules={
            "free_shipping_threshold": 299.0,
            "default_days": 5,
            "origin_zipcode": "01310100",
            "methods": ["pac", "sedex"],
        },
        business_hours={
            "monday": {"open": "09:00", "close": "18:00"},
            "tuesday": {"open": "09:00", "close": "18:00"},
            "wednesday": {"open": "09:00", "close": "18:00"},
            "thursday": {"open": "09:00", "close": "18:00"},
            "friday": {"open": "09:00", "close": "18:00"},
            "saturday": {"open": "09:00", "close": "13:00"},
            "sunday": None,
        },
        whatsapp_number="5511988887777",
        phone_numbers=["5511988887777"],
        max_bot_messages_before_human=25,
    )
    db_session.add(instance)
    await db_session.flush()
    return instance


@pytest.fixture
async def admin_user(db_session: AsyncSession, store: Store) -> User:
    """Usuário administrador da loja de teste."""
    user = User(
        store_id=store.id,
        email="admin@teste.com",
        full_name="Admin Teste",
        hashed_password=hash_password("SenhaTeste123"),
        role=UserRole.ADMIN,
    )
    db_session.add(user)
    await db_session.flush()
    return user


@pytest.fixture
async def attendant_user(db_session: AsyncSession, store: Store) -> User:
    """Usuário atendente da loja de teste."""
    user = User(
        store_id=store.id,
        email="atendente@teste.com",
        full_name="Atendente Teste",
        hashed_password=hash_password("SenhaTeste123"),
        role=UserRole.ATTENDANT,
    )
    db_session.add(user)
    await db_session.flush()
    return user


@pytest.fixture
async def customer(db_session: AsyncSession, store: Store) -> Customer:
    """Cliente de teste."""
    instance = Customer(
        store_id=store.id,
        phone="5511999998888",
        name="Maria Silva",
        address={
            "zipcode": "01310100",
            "street": "Avenida Paulista",
            "number": "1000",
            "district": "Bela Vista",
            "city": "São Paulo",
            "state": "SP",
        },
    )
    instance.email = "maria@example.com"
    instance.cpf = "52998224725"  # CPF válido de teste
    db_session.add(instance)
    await db_session.flush()
    return instance


@pytest.fixture
async def product(db_session: AsyncSession, store: Store) -> Product:
    """Produto de teste com estoque disponível."""
    instance = Product(
        store_id=store.id,
        sku="CAM-001",
        name="Camiseta Básica Algodão",
        description="Camiseta 100% algodão penteado, corte regular.",
        short_description="Camiseta básica de algodão",
        category="camisetas",
        subcategory="básicas",
        brand="Marca Teste",
        tags=["camiseta", "basica", "algodao"],
        base_price=Decimal("99.90"),
        sale_price=Decimal("79.90"),
        cost_price=Decimal("35.00"),
        stock_quantity=50,
        stock_status=StockStatus.IN_STOCK,
        weight_grams=200,
        dimensions={"length_cm": 30, "width_cm": 25, "height_cm": 3},
        attributes={"cor": ["preto", "branco", "azul"], "tamanho": ["P", "M", "G", "GG"]},
        images={"main": "https://cdn.example.com/cam-001.jpg", "gallery": []},
        is_featured=True,
        is_bestseller=True,
        rating=Decimal("4.70"),
        sales_count=120,
    )
    db_session.add(instance)
    await db_session.flush()
    return instance


@pytest.fixture
async def products(db_session: AsyncSession, store: Store, product: Product) -> list[Product]:
    """Catálogo com variedade suficiente para exercitar busca e filtros."""
    extras = [
        Product(
            store_id=store.id,
            sku="CAL-001",
            name="Calça Jeans Skinny",
            description="Calça jeans com elastano.",
            category="calças",
            tags=["calca", "jeans"],
            base_price=Decimal("199.90"),
            sale_price=Decimal("179.90"),
            stock_quantity=10,
            weight_grams=600,
            attributes={"cor": ["azul"], "tamanho": ["36", "38", "40"]},
            sales_count=45,
        ),
        Product(
            store_id=store.id,
            sku="CAM-002",
            name="Camiseta Premium Pima",
            description="Camiseta de algodão pima, toque macio.",
            category="camisetas",
            tags=["camiseta", "premium"],
            base_price=Decimal("189.90"),
            sale_price=Decimal("169.90"),
            stock_quantity=3,
            stock_status=StockStatus.LOW_STOCK,
            weight_grams=180,
            attributes={"cor": ["preto"], "tamanho": ["M", "G"]},
            is_new=True,
            sales_count=8,
        ),
        Product(
            store_id=store.id,
            sku="TEN-001",
            name="Tênis Casual Branco",
            description="Tênis casual em couro sintético.",
            category="calçados",
            tags=["tenis", "casual"],
            base_price=Decimal("299.90"),
            sale_price=Decimal("249.90"),
            stock_quantity=0,
            stock_status=StockStatus.OUT_OF_STOCK,
            weight_grams=800,
            attributes={"cor": ["branco"], "tamanho": ["38", "39", "40"]},
        ),
    ]
    db_session.add_all(extras)
    await db_session.flush()
    return [product, *extras]


@pytest.fixture
async def conversation(db_session: AsyncSession, store: Store, customer: Customer) -> Conversation:
    """Conversa ativa no estado inicial."""
    from app.models.conversation import empty_context

    instance = Conversation(
        store_id=store.id,
        customer_id=customer.id,
        phone=customer.phone,
        status=ConversationStatus.ACTIVE,
        current_state=ConversationState.GREETING,
        context=empty_context(),
    )
    db_session.add(instance)
    await db_session.flush()
    return instance


@pytest.fixture
async def conversation_with_cart(
    db_session: AsyncSession, conversation: Conversation, product: Product
) -> Conversation:
    """Conversa com um item no carrinho, pronta para checkout."""
    conversation.set_cart(
        [
            {
                "product_id": str(product.id),
                "name": product.name,
                "sku": product.sku,
                "quantity": 2,
                "unit_price": float(product.sale_price),
                "attributes": {"cor": "preto", "tamanho": "M"},
                "weight_grams": product.weight_grams,
                "dimensions": product.dimensions,
            }
        ]
    )
    conversation.transition_to(ConversationState.NEED_IDENTIFICATION)
    conversation.transition_to(ConversationState.PRESENTING_OPTIONS)
    conversation.transition_to(ConversationState.CART_REVIEW)
    await db_session.flush()
    return conversation


@pytest.fixture
async def order(
    db_session: AsyncSession,
    store: Store,
    customer: Customer,
    conversation: Conversation,
    product: Product,
) -> Order:
    """Pedido em rascunho com um item."""
    instance = Order(
        store_id=store.id,
        customer_id=customer.id,
        conversation_id=conversation.id,
        order_number=1,
        status=OrderStatus.DRAFT,
        items=[
            {
                "product_id": str(product.id),
                "name": product.name,
                "sku": product.sku,
                "quantity": 2,
                "unit_price": float(product.sale_price),
                "total": float(product.sale_price) * 2,
                "attributes": {"cor": "preto", "tamanho": "M"},
                "weight_grams": 200,
                "dimensions": {"length_cm": 30, "width_cm": 25, "height_cm": 3},
            }
        ],
        shipping_address=dict(customer.address),
    )
    instance.recalculate_totals()
    db_session.add(instance)
    await db_session.flush()
    return instance


@pytest.fixture
async def coupon(db_session: AsyncSession, store: Store) -> Coupon:
    """Cupom de 10% válido."""
    instance = Coupon(
        store_id=store.id,
        code="BEMVINDO10",
        description="10% de desconto na primeira compra",
        discount_type="percentage",
        discount_value=Decimal("10.00"),
        min_order_value=Decimal("50.00"),
        max_discount=Decimal("50.00"),
        usage_limit=100,
        is_active=True,
    )
    db_session.add(instance)
    await db_session.flush()
    return instance


@pytest.fixture
def inbound_message() -> InboundMessage:
    """Mensagem recebida de exemplo."""
    return InboundMessage(
        phone="5511999998888",
        message_id=f"wamid-{uuid.uuid4().hex[:10]}",
        content="Oi, quero comprar uma camiseta preta tamanho M",
        message_type=MessageType.TEXT,
        timestamp=datetime.now(UTC),
        push_name="Maria",
    )


@pytest.fixture
def evolution_webhook_payload() -> dict[str, Any]:
    """Payload cru de webhook da Evolution API."""
    return {
        "event": "messages.upsert",
        "instance": "sales-agent",
        "data": {
            "key": {
                "remoteJid": "5511999998888@s.whatsapp.net",
                "fromMe": False,
                "id": "3EB0C1234567890ABCDEF",
            },
            "pushName": "Maria",
            "message": {"conversation": "Oi, quero uma camiseta preta tamanho M"},
            "messageTimestamp": int(datetime.now(UTC).timestamp()),
        },
    }


def llm_json(
    message: str = "Temos sim! 😊",
    *,
    actions: list[str] | None = None,
    products: list[str] | None = None,
    state: str | None = None,
    handoff: bool = False,
) -> str:
    """Monta uma resposta JSON do LLM para os testes."""
    import json

    return json.dumps(
        {
            "message": message,
            "actions": actions or [],
            "products_to_show": products or [],
            "questions_to_ask": [],
            "state_transition": state,
            "human_handoff_needed": handoff,
            "urgency_level": "normal",
        },
        ensure_ascii=False,
    )
