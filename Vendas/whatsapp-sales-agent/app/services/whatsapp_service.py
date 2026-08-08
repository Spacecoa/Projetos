"""Integração com o WhatsApp (Evolution API e Twilio).

Expõe uma interface única para envio e para o parsing de webhooks, de modo que
o restante da aplicação não conheça o provedor configurado.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import httpx

from app.config import settings
from app.core.circuit_breaker import CircuitBreaker
from app.core.exceptions import WhatsAppError
from app.core.logging import logger
from app.core.security import InMemoryRateLimiter, RateLimiter
from app.utils.constants import WHATSAPP_MAX_TEXT_LENGTH, MessageType
from app.utils.validators import normalize_phone

#: Circuito compartilhado pelo processo — protege contra a API do WhatsApp fora do ar.
whatsapp_circuit = CircuitBreaker(
    "whatsapp",
    failure_threshold=5,
    recovery_timeout=30,
    expected_exceptions=(httpx.HTTPError, WhatsAppError),
)


@dataclass(slots=True)
class InboundMessage:
    """Mensagem recebida, já normalizada entre provedores."""

    phone: str
    message_id: str
    content: str
    message_type: MessageType
    timestamp: datetime
    push_name: str | None = None
    from_me: bool = False
    instance: str | None = None
    media_url: str | None = None
    raw: dict[str, Any] = field(default_factory=dict)

    @property
    def is_empty(self) -> bool:
        """Indica se não há conteúdo processável."""
        return not self.content.strip()


@dataclass(slots=True)
class SendResult:
    """Resultado do envio de uma mensagem."""

    success: bool
    message_id: str | None = None
    error: str | None = None
    raw: dict[str, Any] = field(default_factory=dict)


class WhatsAppService:
    """Cliente do WhatsApp com rate limit por destinatário e retry.

    O rate limit é aplicado *por número de destino* — o limite prático do
    WhatsApp é por conversa, e estourar isso é o caminho mais rápido para ter o
    número bloqueado.
    """

    def __init__(
        self,
        *,
        client: httpx.AsyncClient | None = None,
        redis_client: Any | None = None,
        api_type: str | None = None,
    ) -> None:
        self.api_type = api_type or settings.whatsapp_api_type
        self._client = client
        self._owns_client = client is None
        self._rate_limiter = (
            RateLimiter(redis_client, prefix="ratelimit:wa")
            if redis_client is not None
            else InMemoryRateLimiter()
        )

    # ------------------------------------------------------------- ciclo
    async def __aenter__(self) -> WhatsAppService:
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self.aclose()

    @property
    def client(self) -> httpx.AsyncClient:
        """Cliente HTTP preguiçoso com timeout conservador."""
        if self._client is None:
            self._client = httpx.AsyncClient(
                timeout=httpx.Timeout(20.0, connect=5.0),
                limits=httpx.Limits(max_connections=50, max_keepalive_connections=20),
            )
        return self._client

    async def aclose(self) -> None:
        """Fecha o cliente HTTP se ele pertencer a este serviço."""
        if self._client is not None and self._owns_client:
            await self._client.aclose()
            self._client = None

    # -------------------------------------------------------------- envio
    async def send_text(
        self,
        phone: str,
        text: str,
        *,
        buttons: list[dict[str, str]] | None = None,
        list_options: dict[str, Any] | None = None,
        quoted_message_id: str | None = None,
    ) -> SendResult:
        """Envia uma mensagem de texto, opcionalmente com botões ou lista.

        Args:
            phone: Número do destinatário (qualquer formato; é normalizado).
            text: Corpo da mensagem.
            buttons: Até 3 botões ``{"id": ..., "title": ...}``.
            list_options: Menu em lista com ``title``, ``button_text``, ``sections``.
            quoted_message_id: ID da mensagem a citar na resposta.

        Returns:
            :class:`SendResult` indicando sucesso ou o motivo da falha.
        """
        destination = normalize_phone(phone)
        if not destination:
            return SendResult(success=False, error=f"Telefone inválido: {phone}")
        if not text or not text.strip():
            return SendResult(success=False, error="Mensagem vazia")

        allowed, retry_after = await self._rate_limiter.check(
            destination, limit=settings.whatsapp_send_rate_limit, window_seconds=60
        )
        if not allowed:
            logger.warning(
                "Rate limit de envio atingido", phone=destination, retry_after=retry_after
            )
            return SendResult(success=False, error=f"Rate limit atingido; aguarde {retry_after}s")

        chunks = self._split_text(text)
        result = SendResult(success=False)
        for index, chunk in enumerate(chunks):
            is_last = index == len(chunks) - 1
            result = await self._dispatch_text(
                destination,
                chunk,
                buttons=buttons if is_last else None,
                list_options=list_options if is_last else None,
                quoted_message_id=quoted_message_id if index == 0 else None,
            )
            if not result.success:
                return result
            if not is_last:
                await asyncio.sleep(0.6)  # ritmo humano entre mensagens quebradas
        return result

    async def _dispatch_text(
        self,
        phone: str,
        text: str,
        *,
        buttons: list[dict[str, str]] | None,
        list_options: dict[str, Any] | None,
        quoted_message_id: str | None,
    ) -> SendResult:
        """Roteia o envio para o provedor configurado."""
        try:
            if self.api_type == "twilio":
                return await whatsapp_circuit.call(self._send_twilio_text, phone, text)
            if buttons:
                return await whatsapp_circuit.call(
                    self._send_evolution_buttons, phone, text, buttons
                )
            if list_options:
                return await whatsapp_circuit.call(
                    self._send_evolution_list, phone, text, list_options
                )
            return await whatsapp_circuit.call(
                self._send_evolution_text, phone, text, quoted_message_id
            )
        except WhatsAppError as exc:
            logger.error("Falha ao enviar mensagem", phone=phone, error=exc.message)
            return SendResult(success=False, error=exc.message)
        except Exception as exc:  # noqa: BLE001 - nunca derruba o atendimento
            logger.exception("Erro inesperado no envio de WhatsApp", phone=phone)
            return SendResult(success=False, error=str(exc))

    async def send_media(
        self,
        phone: str,
        media_url: str,
        *,
        media_type: str = "image",
        caption: str | None = None,
        filename: str | None = None,
    ) -> SendResult:
        """Envia imagem, vídeo, áudio ou documento por URL."""
        destination = normalize_phone(phone)
        if not destination:
            return SendResult(success=False, error=f"Telefone inválido: {phone}")

        allowed, retry_after = await self._rate_limiter.check(
            destination, limit=settings.whatsapp_send_rate_limit, window_seconds=60
        )
        if not allowed:
            return SendResult(success=False, error=f"Rate limit atingido; aguarde {retry_after}s")

        payload: dict[str, Any] = {
            "number": destination,
            "mediatype": media_type,
            "media": media_url,
        }
        if caption:
            payload["caption"] = caption[:1024]
        if filename:
            payload["fileName"] = filename

        try:
            data = await whatsapp_circuit.call(
                self._evolution_request, "POST", f"/message/sendMedia/{self._instance}", payload
            )
            return SendResult(success=True, message_id=self._extract_message_id(data), raw=data)
        except Exception as exc:  # noqa: BLE001
            logger.error("Falha ao enviar mídia", phone=destination, error=str(exc))
            return SendResult(success=False, error=str(exc))

    async def send_location(
        self, phone: str, latitude: float, longitude: float, *, name: str = "", address: str = ""
    ) -> SendResult:
        """Envia uma localização (usado para retirada em loja)."""
        destination = normalize_phone(phone)
        if not destination:
            return SendResult(success=False, error=f"Telefone inválido: {phone}")

        payload = {
            "number": destination,
            "name": name,
            "address": address,
            "latitude": latitude,
            "longitude": longitude,
        }
        try:
            data = await whatsapp_circuit.call(
                self._evolution_request, "POST", f"/message/sendLocation/{self._instance}", payload
            )
            return SendResult(success=True, message_id=self._extract_message_id(data), raw=data)
        except Exception as exc:  # noqa: BLE001
            logger.error("Falha ao enviar localização", phone=destination, error=str(exc))
            return SendResult(success=False, error=str(exc))

    async def mark_as_read(self, phone: str, message_id: str) -> bool:
        """Marca uma mensagem como lida (o "visto azul")."""
        destination = normalize_phone(phone)
        if not destination or self.api_type == "twilio":
            return False
        try:
            await self._evolution_request(
                "POST",
                f"/chat/markMessageAsRead/{self._instance}",
                {
                    "readMessages": [
                        {"remoteJid": f"{destination}@s.whatsapp.net", "id": message_id}
                    ]
                },
            )
            return True
        except Exception as exc:  # noqa: BLE001 - cosmético, nunca bloqueia
            logger.debug("Falha ao marcar como lida", error=str(exc))
            return False

    async def typing_indicator(self, phone: str, *, duration_ms: int = 2000) -> bool:
        """Mostra "digitando…" antes de responder.

        Melhora bastante a percepção de naturalidade do atendimento.
        """
        destination = normalize_phone(phone)
        if not destination or self.api_type == "twilio":
            return False
        try:
            await self._evolution_request(
                "POST",
                f"/chat/sendPresence/{self._instance}",
                {
                    "number": destination,
                    "presence": "composing",
                    "delay": min(duration_ms, 15000),
                },
            )
            return True
        except Exception as exc:  # noqa: BLE001 - cosmético
            logger.debug("Falha ao enviar presença", error=str(exc))
            return False

    # ------------------------------------------------------ Evolution API
    @property
    def _instance(self) -> str:
        return settings.evolution_instance

    async def _evolution_request(
        self, method: str, path: str, payload: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        """Executa uma chamada à Evolution API tratando os erros HTTP.

        Raises:
            WhatsAppError: Em erro de rede ou status >= 400.
        """
        url = settings.evolution_api_url.rstrip("/") + path
        headers = {"apikey": settings.evolution_api_key, "Content-Type": "application/json"}

        try:
            response = await self.client.request(method, url, json=payload, headers=headers)
        except httpx.TimeoutException as exc:
            raise WhatsAppError("Timeout na Evolution API") from exc
        except httpx.HTTPError as exc:
            raise WhatsAppError(f"Erro de rede na Evolution API: {exc}") from exc

        if response.status_code >= 400:
            body = response.text[:500]
            logger.error(
                "Evolution API retornou erro",
                status=response.status_code,
                path=path,
                body=body,
            )
            raise WhatsAppError(
                f"Evolution API retornou {response.status_code}",
                status_code=response.status_code,
                payload={"body": body},
            )

        try:
            data = response.json()
        except ValueError:
            return {"raw": response.text}
        return data if isinstance(data, dict) else {"data": data}

    async def _send_evolution_text(
        self, phone: str, text: str, quoted_message_id: str | None = None
    ) -> SendResult:
        payload: dict[str, Any] = {"number": phone, "text": text}
        if quoted_message_id:
            payload["quoted"] = {"key": {"id": quoted_message_id}}

        data = await self._evolution_request("POST", f"/message/sendText/{self._instance}", payload)
        message_id = self._extract_message_id(data)
        logger.info("Mensagem enviada", phone=phone, message_id=message_id, length=len(text))
        return SendResult(success=True, message_id=message_id, raw=data)

    async def _send_evolution_buttons(
        self, phone: str, text: str, buttons: list[dict[str, str]]
    ) -> SendResult:
        payload = {
            "number": phone,
            "title": "",
            "description": text,
            "footer": "",
            "buttons": [
                {
                    "type": "reply",
                    "displayText": str(button.get("title", ""))[:20],
                    "id": str(button.get("id", f"btn_{index}")),
                }
                for index, button in enumerate(buttons[:3])  # o WhatsApp aceita no máximo 3
            ],
        }
        data = await self._evolution_request(
            "POST", f"/message/sendButtons/{self._instance}", payload
        )
        return SendResult(success=True, message_id=self._extract_message_id(data), raw=data)

    async def _send_evolution_list(
        self, phone: str, text: str, list_options: dict[str, Any]
    ) -> SendResult:
        payload = {
            "number": phone,
            "title": list_options.get("title", "Opções"),
            "description": text,
            "buttonText": list_options.get("button_text", "Ver opções"),
            "footerText": list_options.get("footer", ""),
            "sections": list_options.get("sections", []),
        }
        data = await self._evolution_request("POST", f"/message/sendList/{self._instance}", payload)
        return SendResult(success=True, message_id=self._extract_message_id(data), raw=data)

    # ------------------------------------------------------------- Twilio
    async def _send_twilio_text(self, phone: str, text: str) -> SendResult:
        """Envia texto pela API do Twilio (fallback de provedor)."""
        url = (
            f"https://api.twilio.com/2010-04-01/Accounts/"
            f"{settings.twilio_account_sid}/Messages.json"
        )
        data = {
            "From": f"whatsapp:{settings.twilio_whatsapp_number}",
            "To": f"whatsapp:+{phone}",
            "Body": text,
        }
        try:
            response = await self.client.post(
                url,
                data=data,
                auth=(settings.twilio_account_sid, settings.twilio_auth_token),
            )
        except httpx.HTTPError as exc:
            raise WhatsAppError(f"Erro de rede no Twilio: {exc}") from exc

        if response.status_code >= 400:
            raise WhatsAppError(
                f"Twilio retornou {response.status_code}",
                status_code=response.status_code,
                payload={"body": response.text[:500]},
            )

        body = response.json()
        return SendResult(success=True, message_id=body.get("sid"), raw=body)

    # ------------------------------------------------------------ webhook
    @staticmethod
    def parse_inbound_webhook(payload: dict[str, Any]) -> InboundMessage | None:
        """Normaliza o payload de webhook dos provedores suportados.

        Args:
            payload: Corpo JSON recebido no webhook.

        Returns:
            :class:`InboundMessage` ou ``None`` quando o evento não é uma
            mensagem de cliente (status de entrega, presença, mensagem própria).
        """
        if not payload:
            return None

        if "MessageSid" in payload or "SmsMessageSid" in payload:
            return WhatsAppService._parse_twilio_webhook(payload)
        return WhatsAppService._parse_evolution_webhook(payload)

    @staticmethod
    def _parse_evolution_webhook(payload: dict[str, Any]) -> InboundMessage | None:
        """Interpreta o evento ``messages.upsert`` da Evolution API."""
        event = payload.get("event", "")
        if event and event not in {"messages.upsert", "MESSAGES_UPSERT", "messages.update"}:
            return None

        data = payload.get("data") or payload
        if isinstance(data, list):
            data = data[0] if data else {}
        if not isinstance(data, dict):
            return None

        key = data.get("key") or {}
        if key.get("fromMe"):
            return None  # eco das próprias mensagens

        remote_jid = str(key.get("remoteJid") or "")
        if "@g.us" in remote_jid or "@broadcast" in remote_jid:
            return None  # grupos e listas de transmissão não são atendidos

        phone = normalize_phone(remote_jid.split("@")[0])
        if not phone:
            return None

        message = data.get("message") or {}
        content, message_type, media_url = WhatsAppService._extract_evolution_content(message)
        if content is None:
            return None

        timestamp_raw = data.get("messageTimestamp") or data.get("date_time")
        timestamp = WhatsAppService._parse_timestamp(timestamp_raw)

        return InboundMessage(
            phone=phone,
            message_id=str(key.get("id") or ""),
            content=content,
            message_type=message_type,
            timestamp=timestamp,
            push_name=data.get("pushName"),
            instance=payload.get("instance"),
            media_url=media_url,
            raw=payload,
        )

    @staticmethod
    def _extract_evolution_content(
        message: dict[str, Any],
    ) -> tuple[str | None, MessageType, str | None]:
        """Extrai texto, tipo e mídia de um envelope de mensagem."""
        if not message:
            return None, MessageType.TEXT, None

        if "conversation" in message:
            return str(message["conversation"]), MessageType.TEXT, None

        extended = message.get("extendedTextMessage")
        if extended:
            return str(extended.get("text", "")), MessageType.TEXT, None

        button_reply = (message.get("buttonsResponseMessage") or {}).get("selectedDisplayText")
        if button_reply:
            return str(button_reply), MessageType.BUTTON, None

        list_reply = (message.get("listResponseMessage") or {}).get("title")
        if list_reply:
            return str(list_reply), MessageType.LIST, None

        template_reply = (message.get("templateButtonReplyMessage") or {}).get(
            "selectedDisplayText"
        )
        if template_reply:
            return str(template_reply), MessageType.BUTTON, None

        image = message.get("imageMessage")
        if image:
            return str(image.get("caption") or "[imagem]"), MessageType.IMAGE, image.get("url")

        audio = message.get("audioMessage")
        if audio:
            return "[áudio]", MessageType.AUDIO, audio.get("url")

        document = message.get("documentMessage")
        if document:
            caption = document.get("fileName") or "documento"
            return f"[documento: {caption}]", MessageType.DOCUMENT, document.get("url")

        location = message.get("locationMessage")
        if location:
            latitude = location.get("degreesLatitude")
            longitude = location.get("degreesLongitude")
            return f"[localização: {latitude},{longitude}]", MessageType.LOCATION, None

        return None, MessageType.TEXT, None

    @staticmethod
    def _parse_twilio_webhook(payload: dict[str, Any]) -> InboundMessage | None:
        """Interpreta o webhook de mensagem do Twilio."""
        raw_from = str(payload.get("From", "")).replace("whatsapp:", "").lstrip("+")
        phone = normalize_phone(raw_from)
        if not phone:
            return None

        body = str(payload.get("Body", ""))
        media_url = payload.get("MediaUrl0")
        message_type = MessageType.IMAGE if media_url else MessageType.TEXT

        return InboundMessage(
            phone=phone,
            message_id=str(payload.get("MessageSid", "")),
            content=body,
            message_type=message_type,
            timestamp=datetime.now(UTC),
            push_name=payload.get("ProfileName"),
            media_url=media_url,
            raw=payload,
        )

    @staticmethod
    def _parse_timestamp(value: Any) -> datetime:
        """Converte o timestamp do provedor em ``datetime`` UTC."""
        if value is None:
            return datetime.now(UTC)
        try:
            seconds = int(value)
            # Alguns provedores enviam em milissegundos.
            if seconds > 10_000_000_000:
                seconds //= 1000
            return datetime.fromtimestamp(seconds, tz=UTC)
        except (TypeError, ValueError):
            try:
                return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
            except ValueError:
                return datetime.now(UTC)

    # ---------------------------------------------------------- auxiliares
    @staticmethod
    def _extract_message_id(data: dict[str, Any]) -> str | None:
        """Localiza o ID da mensagem nos formatos de resposta conhecidos."""
        key = data.get("key")
        if isinstance(key, dict) and key.get("id"):
            return str(key["id"])
        for field_name in ("id", "messageId", "sid"):
            if data.get(field_name):
                return str(data[field_name])
        return None

    @staticmethod
    def _split_text(text: str, limit: int = WHATSAPP_MAX_TEXT_LENGTH) -> list[str]:
        """Divide textos longos respeitando o limite do WhatsApp.

        A quebra é feita em parágrafos e, se necessário, em linhas — cortar no
        meio de uma frase deixa a mensagem incompreensível.
        """
        if len(text) <= limit:
            return [text]

        chunks: list[str] = []
        current = ""
        for paragraph in text.split("\n\n"):
            candidate = f"{current}\n\n{paragraph}" if current else paragraph
            if len(candidate) <= limit:
                current = candidate
                continue
            if current:
                chunks.append(current)
            while len(paragraph) > limit:
                cut = paragraph.rfind("\n", 0, limit)
                if cut <= 0:
                    cut = limit
                chunks.append(paragraph[:cut])
                paragraph = paragraph[cut:].lstrip()
            current = paragraph
        if current:
            chunks.append(current)
        return chunks


def build_product_buttons(products: list[dict[str, Any]]) -> list[dict[str, str]]:
    """Monta botões de seleção rápida a partir de uma lista de produtos."""
    return [
        {"id": f"product:{product['id']}", "title": str(product.get("nome", ""))[:20]}
        for product in products[:3]
    ]


def build_confirmation_buttons() -> list[dict[str, str]]:
    """Botões padrão de confirmação de pedido."""
    return [
        {"id": "confirm:yes", "title": "✅ Confirmar"},
        {"id": "confirm:add_more", "title": "➕ Mais itens"},
        {"id": "confirm:cancel", "title": "❌ Cancelar"},
    ]
