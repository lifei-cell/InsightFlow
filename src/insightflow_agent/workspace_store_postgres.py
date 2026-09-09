from __future__ import annotations

from datetime import datetime
from uuid import UUID

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from .security import AuthPrincipal
from .workspace_models import (
    AnomalyCheckResult,
    AnomalySubscriptionRecord,
    FavoriteRecord,
    SharedAnalysis,
)


class PostgresWorkspaceStore:
    def __init__(self, dsn: str):
        self.dsn = dsn

    def save_favorite(self, favorite: FavoriteRecord) -> FavoriteRecord:
        with psycopg.connect(self.dsn, row_factory=dict_row) as connection:
            row = connection.execute(
                """
                INSERT INTO agent.analysis_favorites(
                    analysis_id, tenant_id, user_id, note, created_at
                ) VALUES (%s, %s, %s, %s, %s)
                ON CONFLICT (tenant_id, user_id, analysis_id)
                DO UPDATE SET note = EXCLUDED.note
                RETURNING *
                """,
                (
                    UUID(favorite.analysis_id),
                    favorite.tenant_id,
                    favorite.user_id,
                    favorite.note,
                    favorite.created_at,
                ),
            ).fetchone()
        assert row is not None
        return self._favorite(row)

    def list_favorites(self, principal: AuthPrincipal, limit: int = 100) -> list[FavoriteRecord]:
        with psycopg.connect(self.dsn, row_factory=dict_row) as connection:
            rows = connection.execute(
                """
                SELECT * FROM agent.analysis_favorites
                WHERE tenant_id = %s AND user_id = %s
                ORDER BY created_at DESC LIMIT %s
                """,
                (principal.tenant_id, principal.user_id, limit),
            ).fetchall()
        return [self._favorite(row) for row in rows]

    def delete_favorite(self, analysis_id: str, principal: AuthPrincipal) -> bool:
        with psycopg.connect(self.dsn) as connection:
            affected = connection.execute(
                """
                DELETE FROM agent.analysis_favorites
                WHERE analysis_id = %s AND tenant_id = %s AND user_id = %s
                """,
                (UUID(analysis_id), principal.tenant_id, principal.user_id),
            ).rowcount
        return affected > 0

    def save_share(self, token_hash: str, snapshot: SharedAnalysis, principal: AuthPrincipal) -> None:
        with psycopg.connect(self.dsn) as connection:
            connection.execute(
                """
                INSERT INTO agent.analysis_shares(
                    share_id, analysis_id, tenant_id, user_id, token_hash,
                    snapshot_json, created_at, expires_at
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    snapshot.share_id,
                    UUID(snapshot.analysis_id),
                    principal.tenant_id,
                    principal.user_id,
                    token_hash,
                    Jsonb(snapshot.model_dump(mode="json")),
                    snapshot.created_at,
                    snapshot.expires_at,
                ),
            )

    def resolve_share(self, token_hash: str) -> SharedAnalysis | None:
        with psycopg.connect(self.dsn, row_factory=dict_row) as connection:
            row = connection.execute(
                """
                SELECT snapshot_json FROM agent.analysis_shares
                WHERE token_hash = %s AND revoked_at IS NULL
                  AND expires_at > CURRENT_TIMESTAMP
                """,
                (token_hash,),
            ).fetchone()
        return SharedAnalysis.model_validate(row["snapshot_json"]) if row else None

    def revoke_share(self, share_id: UUID, principal: AuthPrincipal) -> bool:
        with psycopg.connect(self.dsn) as connection:
            affected = connection.execute(
                """
                UPDATE agent.analysis_shares SET revoked_at = CURRENT_TIMESTAMP
                WHERE share_id = %s AND tenant_id = %s AND user_id = %s
                  AND revoked_at IS NULL
                """,
                (share_id, principal.tenant_id, principal.user_id),
            ).rowcount
        return affected > 0

    def save_subscription(self, subscription: AnomalySubscriptionRecord) -> AnomalySubscriptionRecord:
        with psycopg.connect(self.dsn) as connection:
            connection.execute(
                """
                INSERT INTO agent.anomaly_subscriptions(
                    subscription_id, tenant_id, user_id, name, metric_id,
                    direction, threshold_percent, interval_hours, active,
                    next_check_at, created_at
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    subscription.subscription_id,
                    subscription.tenant_id,
                    subscription.user_id,
                    subscription.name,
                    subscription.metric_id,
                    subscription.direction,
                    subscription.threshold_percent,
                    subscription.interval_hours,
                    subscription.active,
                    subscription.next_check_at,
                    subscription.created_at,
                ),
            )
        return subscription

    def get_subscription(
        self, subscription_id: UUID, principal: AuthPrincipal
    ) -> AnomalySubscriptionRecord | None:
        with psycopg.connect(self.dsn, row_factory=dict_row) as connection:
            row = connection.execute(
                """
                SELECT * FROM agent.anomaly_subscriptions
                WHERE subscription_id = %s AND tenant_id = %s AND user_id = %s
                  AND active = TRUE
                """,
                (subscription_id, principal.tenant_id, principal.user_id),
            ).fetchone()
        return self._subscription(row) if row else None

    def list_subscriptions(
        self, principal: AuthPrincipal, limit: int = 100
    ) -> list[AnomalySubscriptionRecord]:
        with psycopg.connect(self.dsn, row_factory=dict_row) as connection:
            rows = connection.execute(
                """
                SELECT * FROM agent.anomaly_subscriptions
                WHERE tenant_id = %s AND user_id = %s AND active = TRUE
                ORDER BY created_at DESC LIMIT %s
                """,
                (principal.tenant_id, principal.user_id, limit),
            ).fetchall()
        return [self._subscription(row) for row in rows]

    def delete_subscription(self, subscription_id: UUID, principal: AuthPrincipal) -> bool:
        with psycopg.connect(self.dsn) as connection:
            affected = connection.execute(
                """
                UPDATE agent.anomaly_subscriptions SET active = FALSE
                WHERE subscription_id = %s AND tenant_id = %s AND user_id = %s
                  AND active = TRUE
                """,
                (subscription_id, principal.tenant_id, principal.user_id),
            ).rowcount
        return affected > 0

    def save_anomaly_check(
        self,
        result: AnomalyCheckResult,
        principal: AuthPrincipal,
        next_check_at: datetime,
    ) -> AnomalyCheckResult:
        with psycopg.connect(self.dsn) as connection:
            updated = connection.execute(
                """
                UPDATE agent.anomaly_subscriptions
                SET last_checked_at = %s, next_check_at = %s
                WHERE subscription_id = %s AND tenant_id = %s AND user_id = %s
                  AND active = TRUE
                """,
                (
                    result.checked_at,
                    next_check_at,
                    result.subscription_id,
                    principal.tenant_id,
                    principal.user_id,
                ),
            ).rowcount
            if updated == 0:
                return result
            connection.execute(
                """
                INSERT INTO agent.anomaly_checks(
                    event_id, subscription_id, tenant_id, user_id,
                    result_json, triggered, checked_at
                ) VALUES (%s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    result.event_id,
                    result.subscription_id,
                    principal.tenant_id,
                    principal.user_id,
                    Jsonb(result.model_dump(mode="json")),
                    result.triggered,
                    result.checked_at,
                ),
            )
        return result

    def list_anomaly_events(self, principal: AuthPrincipal, limit: int = 100) -> list[AnomalyCheckResult]:
        with psycopg.connect(self.dsn, row_factory=dict_row) as connection:
            rows = connection.execute(
                """
                SELECT result_json FROM agent.anomaly_checks
                WHERE tenant_id = %s AND user_id = %s AND triggered = TRUE
                ORDER BY checked_at DESC LIMIT %s
                """,
                (principal.tenant_id, principal.user_id, limit),
            ).fetchall()
        return [AnomalyCheckResult.model_validate(row["result_json"]) for row in rows]

    @staticmethod
    def _favorite(row: dict) -> FavoriteRecord:
        return FavoriteRecord(
            analysis_id=str(row["analysis_id"]),
            tenant_id=row["tenant_id"],
            user_id=row["user_id"],
            note=row["note"],
            created_at=row["created_at"],
        )

    @staticmethod
    def _subscription(row: dict) -> AnomalySubscriptionRecord:
        return AnomalySubscriptionRecord(
            subscription_id=row["subscription_id"],
            tenant_id=row["tenant_id"],
            user_id=row["user_id"],
            name=row["name"],
            metric_id=row["metric_id"],
            direction=row["direction"],
            threshold_percent=row["threshold_percent"],
            interval_hours=row["interval_hours"],
            active=row["active"],
            next_check_at=row["next_check_at"],
            last_checked_at=row["last_checked_at"],
            created_at=row["created_at"],
        )
