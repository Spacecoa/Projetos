"""Cálculo de frete e rastreio (Melhor Envio e Correios).

Quando a API do transportador falha, o serviço devolve uma cotação estimada a
partir das regras da loja em vez de propagar o erro: perder a venda porque a
transportadora está fora do ar é o pior desfecho possível.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import TYPE_CHECKING, Any

import httpx

from app.config import settings
from app.core.circuit_breaker import CircuitBreaker
from app.core.exceptions import ShippingError, ValidationError
from app.core.logging import logger
from app.utils.constants import ShippingMethod
from app.utils.formatters import format_currency
from app.utils.validators import normalize_cep

if TYPE_CHECKING:
    from app.models.store import Store

shipping_circuit = CircuitBreaker(
    "shipping",
    failure_threshold=4,
    recovery_timeout=60,
    expected_exceptions=(httpx.HTTPError, ShippingError),
)

#: Peso padrão (g) usado quando o produto não informa peso.
DEFAULT_ITEM_WEIGHT_G = 500
#: Dimensões mínimas aceitas pelos Correios (cm).
MIN_DIMENSIONS = {"length_cm": 16, "width_cm": 11, "height_cm": 2}


@dataclass(slots=True)
class ShippingOption:
    """Uma modalidade de frete cotada."""

    method: ShippingMethod
    carrier: str
    name: str
    price: Decimal
    delivery_days: int
    estimated_date: datetime | None = None
    service_code: str | None = None
    is_estimate: bool = False

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["method"] = self.method.value
        data["price"] = float(self.price)
        data["estimated_date"] = self.estimated_date.isoformat() if self.estimated_date else None
        return data


@dataclass(slots=True)
class TrackingEvent:
    """Um evento na linha do tempo de rastreio."""

    date: datetime
    status: str
    description: str
    location: str = ""


@dataclass(slots=True)
class TrackingInfo:
    """Situação atual de uma encomenda."""

    code: str
    status: str
    delivered: bool = False
    events: list[TrackingEvent] = field(default_factory=list)
    estimated_delivery: datetime | None = None
    url: str | None = None


class ShippingService:
    """Cotação, rastreio e formatação de frete."""

    def __init__(self, *, client: httpx.AsyncClient | None = None) -> None:
        self._client = client
        self._owns_client = client is None

    @property
    def client(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(timeout=httpx.Timeout(15.0, connect=5.0))
        return self._client

    async def aclose(self) -> None:
        if self._client is not None and self._owns_client:
            await self._client.aclose()
            self._client = None

    async def __aenter__(self) -> ShippingService:
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self.aclose()

    # ------------------------------------------------------------ cotação
    async def calculate_shipping(
        self,
        *,
        store: Store,
        destination_zipcode: str,
        items: list[dict[str, Any]],
        subtotal: Decimal | float = 0,
    ) -> list[ShippingOption]:
        """Cota o frete para um destino.

        Args:
            store: Loja (define origem, regras e limite de frete grátis).
            destination_zipcode: CEP de destino.
            items: Itens com ``weight_grams``, ``dimensions`` e ``quantity``.
            subtotal: Subtotal do pedido, para avaliar o frete grátis.

        Returns:
            Opções ordenadas da mais barata para a mais cara. Sempre devolve ao
            menos uma opção.

        Raises:
            ValidationError: CEP de destino inválido.
        """
        destination = normalize_cep(destination_zipcode)
        if not destination:
            raise ValidationError(f"CEP de destino inválido: {destination_zipcode}")

        origin = normalize_cep(
            (store.shipping_rules or {}).get("origin_zipcode") or settings.shipping_origin_zipcode
        )
        if not origin:
            raise ValidationError("CEP de origem da loja não configurado")

        package = self._build_package(items)
        subtotal_decimal = Decimal(str(subtotal or 0))

        options: list[ShippingOption] = []
        try:
            if settings.shipping_provider == "melhor_envio" and settings.melhor_envio_token:
                options = await shipping_circuit.call(
                    self._quote_melhor_envio, origin, destination, package
                )
            elif settings.shipping_provider == "correios" and settings.correios_usuario:
                options = await shipping_circuit.call(
                    self._quote_correios, origin, destination, package
                )
        except Exception as exc:  # noqa: BLE001 - degradação controlada
            logger.warning(
                "Cotação de frete indisponível; usando estimativa",
                provider=settings.shipping_provider,
                error=str(exc)[:200],
            )

        if not options:
            options = self._estimate_options(store, package, destination)

        options = self._apply_free_shipping(store, options, subtotal_decimal)

        if (store.shipping_rules or {}).get("local_pickup"):
            options.append(
                ShippingOption(
                    method=ShippingMethod.PICKUP,
                    carrier="Loja",
                    name="Retirada na loja",
                    price=Decimal("0.00"),
                    delivery_days=1,
                    estimated_date=self.estimate_delivery_date(1),
                )
            )

        options.sort(key=lambda option: (option.price, option.delivery_days))
        logger.info(
            "Frete calculado",
            store_id=str(store.id),
            destination=destination,
            options=len(options),
        )
        return options

    def _build_package(self, items: list[dict[str, Any]]) -> dict[str, Any]:
        """Consolida peso e dimensões dos itens em um único volume."""
        total_weight = 0
        max_length = MIN_DIMENSIONS["length_cm"]
        max_width = MIN_DIMENSIONS["width_cm"]
        total_height = 0

        for item in items:
            quantity = max(1, int(item.get("quantity", 1)))
            weight = int(item.get("weight_grams") or DEFAULT_ITEM_WEIGHT_G)
            total_weight += weight * quantity

            dimensions = item.get("dimensions") or {}
            max_length = max(max_length, int(dimensions.get("length_cm") or 0))
            max_width = max(max_width, int(dimensions.get("width_cm") or 0))
            total_height += int(dimensions.get("height_cm") or 0) * quantity

        return {
            "weight_kg": max(0.3, total_weight / 1000),
            "length_cm": max_length,
            "width_cm": max_width,
            "height_cm": max(MIN_DIMENSIONS["height_cm"], total_height),
            "insurance_value": float(
                sum(
                    float(item.get("unit_price", 0)) * int(item.get("quantity", 1))
                    for item in items
                )
            ),
        }

    async def _quote_melhor_envio(
        self, origin: str, destination: str, package: dict[str, Any]
    ) -> list[ShippingOption]:
        """Cota o frete na API do Melhor Envio."""
        url = settings.melhor_envio_api_url.rstrip("/") + "/api/v2/me/shipment/calculate"
        payload = {
            "from": {"postal_code": origin},
            "to": {"postal_code": destination},
            "package": {
                "weight": round(package["weight_kg"], 3),
                "width": package["width_cm"],
                "height": package["height_cm"],
                "length": package["length_cm"],
            },
            "options": {"insurance_value": package["insurance_value"], "receipt": False},
        }
        headers = {
            "Authorization": f"Bearer {settings.melhor_envio_token}",
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": f"{settings.app_name} ({settings.admin_notification_email})",
        }

        try:
            response = await self.client.post(url, json=payload, headers=headers)
        except httpx.HTTPError as exc:
            raise ShippingError(f"Erro de rede no Melhor Envio: {exc}") from exc

        if response.status_code >= 400:
            raise ShippingError(
                f"Melhor Envio retornou {response.status_code}",
                status_code=response.status_code,
                payload={"body": response.text[:300]},
            )

        options: list[ShippingOption] = []
        for entry in response.json():
            if entry.get("error") or not entry.get("price"):
                continue
            days = int(entry.get("delivery_time") or 5)
            options.append(
                ShippingOption(
                    method=ShippingMethod.MELHOR_ENVIO,
                    carrier=(entry.get("company") or {}).get("name", "Melhor Envio"),
                    name=str(entry.get("name", "Entrega")),
                    price=Decimal(str(entry["price"])).quantize(Decimal("0.01")),
                    delivery_days=days,
                    estimated_date=self.estimate_delivery_date(days),
                    service_code=str(entry.get("id")),
                )
            )
        return options

    async def _quote_correios(
        self, origin: str, destination: str, package: dict[str, Any]
    ) -> list[ShippingOption]:
        """Cota o frete na API dos Correios (PAC e SEDEX)."""
        url = settings.correios_api_url.rstrip("/") + "/preco/v1/nacional"
        services = {
            "03298": (ShippingMethod.PAC, "PAC", 8),
            "03220": (ShippingMethod.SEDEX, "SEDEX", 3),
        }

        options: list[ShippingOption] = []
        for code, (method, name, default_days) in services.items():
            params = {
                "coProduto": code,
                "cepOrigem": origin,
                "cepDestino": destination,
                "psObjeto": int(package["weight_kg"] * 1000),
                "comprimento": package["length_cm"],
                "largura": package["width_cm"],
                "altura": package["height_cm"],
            }
            try:
                response = await self.client.get(
                    url,
                    params=params,
                    auth=(settings.correios_usuario, settings.correios_senha),
                )
            except httpx.HTTPError as exc:
                raise ShippingError(f"Erro de rede nos Correios: {exc}") from exc

            if response.status_code >= 400:
                logger.warning(
                    "Correios recusou a cotação",
                    service=name,
                    status=response.status_code,
                )
                continue

            data = response.json()
            raw_price = str(data.get("pcFinal") or data.get("vlPreco") or "0")
            price = Decimal(raw_price.replace(".", "").replace(",", "."))
            if price <= 0:
                continue

            days = int(data.get("prazoEntrega") or default_days)
            options.append(
                ShippingOption(
                    method=method,
                    carrier="Correios",
                    name=name,
                    price=price.quantize(Decimal("0.01")),
                    delivery_days=days,
                    estimated_date=self.estimate_delivery_date(days),
                    service_code=code,
                )
            )
        return options

    def _estimate_options(
        self, store: Store, package: dict[str, Any], destination: str
    ) -> list[ShippingOption]:
        """Estimativa local usada quando o transportador não responde.

        A tabela é conservadora (arredonda para cima) para não prometer um
        valor que a loja não consiga honrar.
        """
        rules = store.shipping_rules or {}
        base_price = Decimal(str(rules.get("estimated_base_price", "19.90")))
        per_kg = Decimal(str(rules.get("estimated_price_per_kg", "6.00")))
        default_days = int(rules.get("default_days", 7))

        # Regiões distantes (Norte/Nordeste) custam e demoram mais.
        region_digit = int(destination[0])
        distance_factor = Decimal("1.0") if region_digit in (0, 1) else Decimal("1.4")
        if region_digit in (6, 7):
            distance_factor = Decimal("1.8")

        weight_component = Decimal(str(round(package["weight_kg"], 2))) * per_kg
        pac_price = ((base_price + weight_component) * distance_factor).quantize(Decimal("0.01"))
        sedex_price = (pac_price * Decimal("1.7")).quantize(Decimal("0.01"))
        pac_days = default_days + (2 if distance_factor > 1 else 0)
        sedex_days = max(2, pac_days // 2)

        return [
            ShippingOption(
                method=ShippingMethod.PAC,
                carrier="Correios",
                name="PAC (estimado)",
                price=pac_price,
                delivery_days=pac_days,
                estimated_date=self.estimate_delivery_date(pac_days),
                is_estimate=True,
            ),
            ShippingOption(
                method=ShippingMethod.SEDEX,
                carrier="Correios",
                name="SEDEX (estimado)",
                price=sedex_price,
                delivery_days=sedex_days,
                estimated_date=self.estimate_delivery_date(sedex_days),
                is_estimate=True,
            ),
        ]

    def _apply_free_shipping(
        self, store: Store, options: list[ShippingOption], subtotal: Decimal
    ) -> list[ShippingOption]:
        """Zera o frete da modalidade mais barata quando o pedido dá direito."""
        threshold = store.free_shipping_threshold
        if threshold is None or subtotal < Decimal(str(threshold)):
            return options
        if not options:
            return options

        cheapest = min(options, key=lambda option: option.price)
        free_option = ShippingOption(
            method=ShippingMethod.FREE,
            carrier=cheapest.carrier,
            name="Frete grátis 🎁",
            price=Decimal("0.00"),
            delivery_days=cheapest.delivery_days,
            estimated_date=cheapest.estimated_date,
            service_code=cheapest.service_code,
            is_estimate=cheapest.is_estimate,
        )
        return [free_option] + [option for option in options if option is not cheapest]

    # ------------------------------------------------------------- rastreio
    async def get_tracking_info(self, tracking_code: str) -> TrackingInfo:
        """Consulta a situação de uma encomenda.

        Nunca levanta exceção: devolve um :class:`TrackingInfo` com status
        ``desconhecido`` quando a consulta falha, para que o cliente receba ao
        menos o link público de rastreio.
        """
        code = (tracking_code or "").strip().upper()
        if not code:
            return TrackingInfo(code="", status="código não informado")

        public_url = f"https://rastreamento.correios.com.br/app/index.php?objeto={code}"
        try:
            if settings.shipping_provider == "melhor_envio" and settings.melhor_envio_token:
                return await self._track_melhor_envio(code, public_url)
            return await self._track_correios(code, public_url)
        except Exception as exc:  # noqa: BLE001 - rastreio nunca quebra o fluxo
            logger.warning("Consulta de rastreio falhou", code=code, error=str(exc)[:200])
            return TrackingInfo(code=code, status="consulta indisponível", url=public_url)

    async def _track_melhor_envio(self, code: str, public_url: str) -> TrackingInfo:
        """Rastreia via API do Melhor Envio."""
        url = settings.melhor_envio_api_url.rstrip("/") + "/api/v2/me/shipment/tracking"
        headers = {
            "Authorization": f"Bearer {settings.melhor_envio_token}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
        response = await self.client.post(url, json={"orders": [code]}, headers=headers)
        if response.status_code >= 400:
            raise ShippingError(f"Melhor Envio retornou {response.status_code}")

        payload = response.json()
        entry = next(iter(payload.values()), {}) if isinstance(payload, dict) else {}
        events = [
            TrackingEvent(
                date=self._parse_date(item.get("created_at")),
                status=str(item.get("status", "")),
                description=str(item.get("message", "")),
                location=str(item.get("location", "")),
            )
            for item in (entry.get("tracking_events") or entry.get("events") or [])
        ]
        status = str(entry.get("status") or (events[0].status if events else "postado"))
        return TrackingInfo(
            code=code,
            status=status,
            delivered=status.lower() in {"delivered", "entregue"},
            events=events,
            url=entry.get("tracking_url") or public_url,
        )

    async def _track_correios(self, code: str, public_url: str) -> TrackingInfo:
        """Rastreia via API dos Correios."""
        url = settings.correios_api_url.rstrip("/") + f"/srorastro/v1/objetos/{code}"
        response = await self.client.get(
            url, auth=(settings.correios_usuario, settings.correios_senha)
        )
        if response.status_code >= 400:
            raise ShippingError(f"Correios retornou {response.status_code}")

        payload = response.json()
        objects = payload.get("objetos") or []
        if not objects:
            return TrackingInfo(code=code, status="não encontrado", url=public_url)

        raw_events = objects[0].get("eventos") or []
        events = [
            TrackingEvent(
                date=self._parse_date(item.get("dtHrCriado")),
                status=str(item.get("codigo", "")),
                description=str(item.get("descricao", "")),
                location=str((item.get("unidade") or {}).get("nome", "")),
            )
            for item in raw_events
        ]
        delivered = any("entregue" in event.description.lower() for event in events)
        status = events[0].description if events else "postado"
        return TrackingInfo(
            code=code, status=status, delivered=delivered, events=events, url=public_url
        )

    @staticmethod
    def _parse_date(value: Any) -> datetime:
        """Interpreta as várias representações de data dos transportadores."""
        if not value:
            return datetime.now(UTC)
        try:
            return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        except ValueError:
            for fmt in ("%d/%m/%Y %H:%M", "%Y-%m-%d %H:%M:%S", "%d/%m/%Y"):
                try:
                    return datetime.strptime(str(value), fmt).replace(tzinfo=UTC)
                except ValueError:
                    continue
            return datetime.now(UTC)

    # ---------------------------------------------------------- auxiliares
    @staticmethod
    def estimate_delivery_date(business_days: int, *, start: datetime | None = None) -> datetime:
        """Soma dias úteis a uma data, pulando sábados e domingos."""
        current = start or datetime.now(UTC)
        remaining = max(0, business_days)
        while remaining > 0:
            current += timedelta(days=1)
            if current.weekday() < 5:
                remaining -= 1
        return current

    @staticmethod
    def format_shipping_options(options: list[ShippingOption], *, currency: str = "BRL") -> str:
        """Formata as opções de frete para uma mensagem de WhatsApp."""
        if not options:
            return "Não consegui calcular o frete para esse CEP. Pode confirmar o número?"

        lines = ["📦 *Opções de entrega:*", ""]
        for index, option in enumerate(options[:4], start=1):
            price = "*Grátis* 🎁" if option.price <= 0 else format_currency(option.price, currency)
            days = (
                "1 dia útil" if option.delivery_days == 1 else f"{option.delivery_days} dias úteis"
            )
            suffix = " _(estimado)_" if option.is_estimate else ""
            lines.append(f"{index}. *{option.name}* — {price} · {days}{suffix}")

        lines.append("")
        lines.append("Qual dessas você prefere?")
        return "\n".join(lines)

    @staticmethod
    def format_tracking_message(info: TrackingInfo) -> str:
        """Formata a situação do rastreio para o cliente."""
        if info.delivered:
            header = "✅ *Seu pedido foi entregue!*"
        elif info.events:
            header = "🚚 *Acompanhe seu pedido:*"
        else:
            header = "📦 *Status do envio:*"

        lines = [header, "", f"Código: `{info.code}`", f"Status: {info.status}"]
        if info.events:
            latest = info.events[0]
            lines.append(
                f"Última atualização: {latest.description}"
                + (f" — {latest.location}" if latest.location else "")
            )
        if info.url:
            lines.append(f"\nDetalhes: {info.url}")
        return "\n".join(lines)
