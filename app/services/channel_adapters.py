"""Thin channel adapter interface for cross-channel bot continuity."""
from __future__ import annotations

import datetime
from dataclasses import dataclass
from typing import Any, Protocol


@dataclass(frozen=True)
class InboundMessage:
    channel: str
    external_id: str
    body: str
    name: str | None = None
    phone: str | None = None
    email: str | None = None
    idempotency_key: str | None = None


@dataclass(frozen=True)
class OutboundMessage:
    channel: str
    message_type: str  # "text" | "template" | "email"
    body: str
    template_name: str | None = None
    stub: bool = False


class ChannelAdapter(Protocol):
    channel: str

    def parse_inbound(self, payload: dict[str, Any]) -> InboundMessage:
        ...

    def format_outbound(
        self,
        body: str,
        *,
        last_inbound_at: datetime.datetime | None = None,
        template_name: str | None = None,
    ) -> OutboundMessage:
        ...


class WebChannelAdapter:
    """Real adapter for the TaskOmni web chat widget."""

    channel = "web"

    def parse_inbound(self, payload: dict[str, Any]) -> InboundMessage:
        external_id = str(payload.get("visitor_id") or payload.get("external_id") or "").strip()
        if not external_id:
            raise ValueError("visitor_id is required for web channel")
        body = str(payload.get("message") or payload.get("body") or "").strip()
        if not body:
            raise ValueError("message body is required")
        return InboundMessage(
            channel=self.channel,
            external_id=external_id,
            body=body,
            name=str(payload["name"]).strip() if payload.get("name") else None,
            email=str(payload["email"]).strip() if payload.get("email") else None,
            idempotency_key=str(payload["idempotency_key"]).strip()
            if payload.get("idempotency_key")
            else None,
        )

    def format_outbound(
        self,
        body: str,
        *,
        last_inbound_at: datetime.datetime | None = None,
        template_name: str | None = None,
    ) -> OutboundMessage:
        return OutboundMessage(channel=self.channel, message_type="text", body=body, stub=False)


class WhatsAppChannelAdapter:
    """WhatsApp stub enforcing the 24-hour customer service window and template requirement."""

    channel = "whatsapp"
    SESSION_WINDOW = datetime.timedelta(hours=24)

    def parse_inbound(self, payload: dict[str, Any]) -> InboundMessage:
        external_id = str(payload.get("from") or payload.get("external_id") or "").strip()
        if not external_id:
            raise ValueError("from phone/external_id is required for whatsapp channel")
        body = str(payload.get("body") or payload.get("text") or "").strip()
        if not body:
            raise ValueError("message body is required")
        return InboundMessage(
            channel=self.channel,
            external_id=external_id,
            body=body,
            name=str(payload["profile_name"]).strip() if payload.get("profile_name") else None,
            phone=external_id,
            idempotency_key=str(payload["message_id"]).strip()
            if payload.get("message_id")
            else None,
        )

    def format_outbound(
        self,
        body: str,
        *,
        last_inbound_at: datetime.datetime | None = None,
        template_name: str | None = None,
    ) -> OutboundMessage:
        now = datetime.datetime.now(datetime.timezone.utc)
        in_window = False
        if last_inbound_at is not None:
            ts = (
                last_inbound_at
                if last_inbound_at.tzinfo is not None
                else last_inbound_at.replace(tzinfo=datetime.timezone.utc)
            )
            in_window = (now - ts) <= self.SESSION_WINDOW

        if not in_window:
            if not template_name:
                raise ValueError(
                    "WhatsApp 24-hour session window expired; an approved template_name is required"
                )
            return OutboundMessage(
                channel=self.channel,
                message_type="template",
                body=body,
                template_name=template_name,
                stub=True,
            )

        return OutboundMessage(
            channel=self.channel,
            message_type="text",
            body=body,
            stub=True,
        )


class TelegramChannelAdapter:
    """Telegram stub adapter."""

    channel = "telegram"

    def parse_inbound(self, payload: dict[str, Any]) -> InboundMessage:
        external_id = str(payload.get("chat_id") or payload.get("external_id") or "").strip()
        if not external_id:
            raise ValueError("chat_id is required for telegram channel")
        body = str(payload.get("text") or payload.get("body") or "").strip()
        if not body:
            raise ValueError("message body is required")
        return InboundMessage(
            channel=self.channel,
            external_id=external_id,
            body=body,
            name=str(payload["username"]).strip() if payload.get("username") else None,
            idempotency_key=str(payload["update_id"]).strip()
            if payload.get("update_id")
            else None,
        )

    def format_outbound(
        self,
        body: str,
        *,
        last_inbound_at: datetime.datetime | None = None,
        template_name: str | None = None,
    ) -> OutboundMessage:
        return OutboundMessage(channel=self.channel, message_type="text", body=body, stub=True)


class EmailChannelAdapter:
    """Email stub adapter."""

    channel = "email"

    def parse_inbound(self, payload: dict[str, Any]) -> InboundMessage:
        external_id = str(payload.get("from_email") or payload.get("external_id") or "").strip()
        if not external_id:
            raise ValueError("from_email is required for email channel")
        body = str(payload.get("body") or payload.get("text") or "").strip()
        if not body:
            raise ValueError("message body is required")
        return InboundMessage(
            channel=self.channel,
            external_id=external_id,
            body=body,
            name=str(payload["from_name"]).strip() if payload.get("from_name") else None,
            email=external_id,
            idempotency_key=str(payload["message_id"]).strip()
            if payload.get("message_id")
            else None,
        )

    def format_outbound(
        self,
        body: str,
        *,
        last_inbound_at: datetime.datetime | None = None,
        template_name: str | None = None,
    ) -> OutboundMessage:
        return OutboundMessage(channel=self.channel, message_type="email", body=body, stub=True)


_ADAPTERS: dict[str, ChannelAdapter] = {
    "web": WebChannelAdapter(),
    "whatsapp": WhatsAppChannelAdapter(),
    "telegram": TelegramChannelAdapter(),
    "email": EmailChannelAdapter(),
}


def get_channel_adapter(channel: str) -> ChannelAdapter:
    key = channel.strip().lower()
    adapter = _ADAPTERS.get(key)
    if adapter is None:
        raise ValueError(f"Unsupported channel: {channel}")
    return adapter
