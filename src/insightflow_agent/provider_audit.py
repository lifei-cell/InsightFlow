from __future__ import annotations

import json
import threading
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal, Protocol
from uuid import uuid4


@dataclass(frozen=True)
class ProviderAuditEvent:
    provider_id: str
    model_id: str
    model_version: str
    event_type: Literal["response", "blocked", "health", "cost_alert"]
    outcome: str
    event_id: str = field(default_factory=lambda: str(uuid4()))
    occurred_at: datetime = field(default_factory=lambda: datetime.now(UTC))
    status_code: int | None = None
    reason: str | None = None
    request_id: str | None = None
    client_request_id: str | None = None
    payload_hash: str | None = None
    prompt_hash: str | None = None
    catalog_hash: str | None = None
    duration_ms: float | None = None
    input_tokens: int = 0
    cached_input_tokens: int = 0
    output_tokens: int = 0
    total_tokens: int = 0
    estimated_cost_usd: float | None = None
    rate_limits: dict[str, str] = field(default_factory=dict)

    def as_json(self) -> str:
        payload: dict[str, Any] = asdict(self)
        payload["occurred_at"] = self.occurred_at.isoformat()
        return json.dumps(payload, ensure_ascii=False, separators=(",", ":"), sort_keys=True)


class ProviderAuditSink(Protocol):
    def record(self, event: ProviderAuditEvent) -> None: ...


class NullProviderAuditSink:
    def record(self, event: ProviderAuditEvent) -> None:
        return None


class InMemoryProviderAuditSink:
    def __init__(self):
        self.events: list[ProviderAuditEvent] = []

    def record(self, event: ProviderAuditEvent) -> None:
        self.events.append(event)


class JsonLinesProviderAuditSink:
    def __init__(self, path: Path):
        self.path = path
        self._lock = threading.Lock()

    def record(self, event: ProviderAuditEvent) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._lock, self.path.open("a", encoding="utf-8", newline="\n") as stream:
            stream.write(event.as_json() + "\n")
