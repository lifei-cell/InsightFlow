from __future__ import annotations

from datetime import datetime
from typing import Protocol
from uuid import UUID

from .security import AuthPrincipal
from .workspace_models import (
    AnomalyCheckResult,
    AnomalySubscriptionRecord,
    FavoriteRecord,
    SharedAnalysis,
)


class WorkspaceItemNotFoundError(LookupError):
    pass


class WorkspaceStore(Protocol):
    def save_favorite(self, favorite: FavoriteRecord) -> FavoriteRecord: ...

    def list_favorites(self, principal: AuthPrincipal, limit: int = 100) -> list[FavoriteRecord]: ...

    def delete_favorite(self, analysis_id: str, principal: AuthPrincipal) -> bool: ...

    def save_share(self, token_hash: str, snapshot: SharedAnalysis, principal: AuthPrincipal) -> None: ...

    def resolve_share(self, token_hash: str) -> SharedAnalysis | None: ...

    def revoke_share(self, share_id: UUID, principal: AuthPrincipal) -> bool: ...

    def save_subscription(self, subscription: AnomalySubscriptionRecord) -> AnomalySubscriptionRecord: ...

    def get_subscription(
        self, subscription_id: UUID, principal: AuthPrincipal
    ) -> AnomalySubscriptionRecord | None: ...

    def list_subscriptions(
        self, principal: AuthPrincipal, limit: int = 100
    ) -> list[AnomalySubscriptionRecord]: ...

    def delete_subscription(self, subscription_id: UUID, principal: AuthPrincipal) -> bool: ...

    def save_anomaly_check(
        self, result: AnomalyCheckResult, principal: AuthPrincipal, next_check_at: datetime
    ) -> AnomalyCheckResult: ...

    def list_anomaly_events(self, principal: AuthPrincipal, limit: int = 100) -> list[AnomalyCheckResult]: ...
