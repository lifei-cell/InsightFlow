from __future__ import annotations

from datetime import datetime
from threading import Lock
from uuid import UUID

from .security import AuthPrincipal
from .workspace_models import (
    AnomalyCheckResult,
    AnomalySubscriptionRecord,
    FavoriteRecord,
    SharedAnalysis,
)


class InMemoryWorkspaceStore:
    def __init__(self) -> None:
        self._favorites: dict[tuple[UUID, UUID, str], FavoriteRecord] = {}
        self._shares: dict[str, tuple[AuthPrincipal, SharedAnalysis, bool]] = {}
        self._subscriptions: dict[UUID, AnomalySubscriptionRecord] = {}
        self._checks: list[tuple[AuthPrincipal, AnomalyCheckResult]] = []
        self._lock = Lock()

    def save_favorite(self, favorite: FavoriteRecord) -> FavoriteRecord:
        key = (favorite.tenant_id, favorite.user_id, favorite.analysis_id)
        with self._lock:
            existing = self._favorites.get(key)
            if existing is not None:
                favorite = favorite.model_copy(update={"created_at": existing.created_at})
            self._favorites[key] = favorite
            return favorite

    def list_favorites(self, principal: AuthPrincipal, limit: int = 100) -> list[FavoriteRecord]:
        with self._lock:
            items = [
                item
                for (tenant_id, user_id, _), item in self._favorites.items()
                if (tenant_id, user_id) == (principal.tenant_id, principal.user_id)
            ]
            return sorted(items, key=lambda item: item.created_at, reverse=True)[:limit]

    def delete_favorite(self, analysis_id: str, principal: AuthPrincipal) -> bool:
        key = (principal.tenant_id, principal.user_id, analysis_id)
        with self._lock:
            return self._favorites.pop(key, None) is not None

    def save_share(self, token_hash: str, snapshot: SharedAnalysis, principal: AuthPrincipal) -> None:
        with self._lock:
            self._shares[token_hash] = (principal, snapshot, False)

    def resolve_share(self, token_hash: str) -> SharedAnalysis | None:
        with self._lock:
            record = self._shares.get(token_hash)
            if record is None or record[2]:
                return None
            snapshot = record[1]
            if snapshot.expires_at <= datetime.now(snapshot.expires_at.tzinfo):
                return None
            return snapshot

    def revoke_share(self, share_id: UUID, principal: AuthPrincipal) -> bool:
        with self._lock:
            for token_hash, (owner, snapshot, revoked) in self._shares.items():
                if snapshot.share_id == share_id and owner == principal and not revoked:
                    self._shares[token_hash] = (owner, snapshot, True)
                    return True
            return False

    def save_subscription(self, subscription: AnomalySubscriptionRecord) -> AnomalySubscriptionRecord:
        with self._lock:
            self._subscriptions[subscription.subscription_id] = subscription
            return subscription

    def get_subscription(
        self, subscription_id: UUID, principal: AuthPrincipal
    ) -> AnomalySubscriptionRecord | None:
        with self._lock:
            item = self._subscriptions.get(subscription_id)
            if item is None or (item.tenant_id, item.user_id) != (
                principal.tenant_id,
                principal.user_id,
            ):
                return None
            return item

    def list_subscriptions(
        self, principal: AuthPrincipal, limit: int = 100
    ) -> list[AnomalySubscriptionRecord]:
        with self._lock:
            items = [
                item
                for item in self._subscriptions.values()
                if (item.tenant_id, item.user_id) == (principal.tenant_id, principal.user_id)
            ]
            return sorted(items, key=lambda item: item.created_at, reverse=True)[:limit]

    def delete_subscription(self, subscription_id: UUID, principal: AuthPrincipal) -> bool:
        with self._lock:
            item = self._subscriptions.get(subscription_id)
            if item is None or (item.tenant_id, item.user_id) != (
                principal.tenant_id,
                principal.user_id,
            ):
                return False
            del self._subscriptions[subscription_id]
            return True

    def save_anomaly_check(
        self,
        result: AnomalyCheckResult,
        principal: AuthPrincipal,
        next_check_at: datetime,
    ) -> AnomalyCheckResult:
        with self._lock:
            subscription = self._subscriptions[result.subscription_id]
            self._subscriptions[result.subscription_id] = subscription.model_copy(
                update={"last_checked_at": result.checked_at, "next_check_at": next_check_at}
            )
            self._checks.append((principal, result))
            return result

    def list_anomaly_events(self, principal: AuthPrincipal, limit: int = 100) -> list[AnomalyCheckResult]:
        with self._lock:
            items = [item for owner, item in self._checks if owner == principal and item.triggered]
            return sorted(items, key=lambda item: item.checked_at, reverse=True)[:limit]
