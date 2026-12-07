"""Notifikation af driften (24/7) ved hændelser, der kræver handling.

LogNotifier skriver altid hændelsen i loggen. Er NOTIFY_WEBHOOK_URL sat, sendes den også til en webhook,
fx en Teams-, Slack- eller Discord-kanal eller webhook.site under demo.
"""

from __future__ import annotations

import logging

import httpx

from app.domain.events import DomainEvent, EventType

logger = logging.getLogger(__name__)

_HEADLINES = {
    EventType.GRID_CAPACITY_EXCEEDED: "NETTILSLUTNING OVERSKREDET",
    EventType.CHARGE_POINT_FAULTED: "LADESTANDER I FEJL",
    EventType.PEAK_RISK_DETECTED: "SPIDSLAST VARSLET",
}


def format_message(event: DomainEvent) -> str:
    headline = _HEADLINES.get(event.event_type, event.event_type.value)
    where = f"{event.site_id}" + (f"/{event.charge_point_id}" if event.charge_point_id else "")
    details = ", ".join(f"{k}={v}" for k, v in event.payload.items() if not isinstance(v, list | dict))
    return f"{headline} på {where}: {details}"


class LogNotifier:
    def notify(self, event: DomainEvent) -> None:
        logger.warning(format_message(event), extra={"event_type": event.event_type.value, "site_id": event.site_id})


class WebhookNotifier:
    def __init__(self, url: str, timeout_seconds: float = 3.0) -> None:
        self._url = url
        self._timeout = timeout_seconds
        self._log = LogNotifier()

    def notify(self, event: DomainEvent) -> None:
        self._log.notify(event)
        message = format_message(event)
        body = {
            "text": message,  # Slack / Teams
            "content": message,  # Discord
            "event": {
                "event_id": event.event_id,
                "event_type": event.event_type.value,
                "site_id": event.site_id,
                "charge_point_id": event.charge_point_id,
                "occurred_at": event.occurred_at.isoformat(),
                "payload": event.payload,
            },
        }
        try:
            httpx.post(self._url, json=body, timeout=self._timeout).raise_for_status()
        except httpx.HTTPError as exc:
            # En fejlende notifikationskanal må ikke vælte ladestyringen. Hændelsen er allerede gemt.
            logger.error(
                f"Webhook-notifikation fejlede: {type(exc).__name__}",
                extra={"event_type": event.event_type.value, "site_id": event.site_id},
            )
