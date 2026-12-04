"""Публичный анализ аномалий и append-only административные решения."""
from __future__ import annotations

import hashlib
import json
import re
import uuid
from datetime import datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Header, Query, Request
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, ConfigDict, field_validator, model_validator
from psycopg import errors as pg_errors

from .. import dto, params as normalize
from ..cached import serve
from ..errors import ApiProblem, BadRequest, NotFound
from ..security import Principal, require_csrf, require_roles
from ..sql import analysis as sql

router = APIRouter()

ANALYSIS_TAGS = frozenset({"analysis"})
DISCLAIMER = ("Сигнал аномальной динамики носит информационный характер и сам по себе "
              "не доказывает искусственное происхождение активности или действия университета.")
METHODOLOGY_VERSION = "anomaly-dynamics-v2"
# Названия уровней — те же, что пишет модуль анализа (ADR-006); API его не
# импортирует, совпадение проверяет тест.
LEVEL_LABELS = {
    0: "нет признаков",
    1: "слабый сигнал",
    2: "выраженная аномалия",
    3: "признаки искусственной активности",
}
LEVEL_SYMBOLS = {0: "○", 1: "◔", 2: "◑", 3: "●"}
INSUFFICIENT_DATA = "недостаточно точных данных"
NOT_ANALYZED = "ещё не проанализирован"
NOT_ANALYZED_SYMBOL = "·"


class ManualSignal(BaseModel):
    model_config = ConfigDict(extra="forbid")
    metric: Literal["views", "reactions", "comments", "shares"]
    severity: Literal["low", "medium", "high"]
    explanationCode: str
    suspiciousStartAt: datetime
    suspiciousEndAt: datetime
    evidence: dict[str, str | int | float | bool | None]

    @field_validator("explanationCode")
    @classmethod
    def explanation(cls, value: str) -> str:
        if not re.fullmatch(r"[a-z0-9_]{1,80}", value):
            raise ValueError("invalid explanation code")
        return value

    @model_validator(mode="after")
    def interval_and_evidence(self) -> "ManualSignal":
        if (self.suspiciousStartAt.tzinfo is None or self.suspiciousEndAt.tzinfo is None
                or self.suspiciousEndAt <= self.suspiciousStartAt
                or len(self.evidence) > 32
                or len(json.dumps(self.evidence, ensure_ascii=False).encode()) > 8000):
            raise ValueError("invalid anomaly interval or evidence")
        return self


class Review(BaseModel):
    model_config = ConfigDict(extra="forbid")
    decision: Literal["explained", "unresolved", "data_error", "dismissed"]
    privateComment: str | None = None

    @field_validator("privateComment")
    @classmethod
    def comment(cls, value: str | None) -> str | None:
        if value is not None and len(value) > 2000:
            raise ValueError("comment is too long")
        return value


def _uuid(value: str, name: str) -> uuid.UUID:
    try:
        parsed = uuid.UUID(value)
    except ValueError as error:
        raise BadRequest(f"{name} должен быть UUID") from error
    if str(parsed) != value.lower():
        raise BadRequest(f"{name} должен быть каноническим UUID")
    return parsed


def _digest(value: dict[str, Any]) -> str:
    encoded = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                         default=str).encode()
    return hashlib.sha256(encoded).hexdigest()


def _command_error(error: Exception) -> ApiProblem:
    if isinstance(error, pg_errors.NoDataFound):
        return NotFound("Сигнал аномалии не найден")
    if isinstance(error, (pg_errors.UniqueViolation, pg_errors.ForeignKeyViolation)):
        return ApiProblem(409, "Conflict", "Конфликт идемпотентности или версии",
                          "urn:m-ranked:problem:conflict")
    if isinstance(error, (pg_errors.CheckViolation, pg_errors.InvalidParameterValue,
                          pg_errors.RaiseException)):
        return BadRequest("Команда анализа отклонена")
    return ApiProblem(500, "Internal Server Error", "Команда анализа не выполнена")


@router.get("/api/v1/publications/{legacyId}/anomaly-analysis", tags=["Query"])
async def publication_analysis(legacyId: str, request: Request, legacyType: str = Query("posts")) -> Response:
    if legacyType not in ("posts", "platform_posts"):
        raise BadRequest("неподдерживаемый legacyType")
    entity_uuid, legacy_id = normalize.entity_id(legacyId)

    async def build(dataset_revision: int, committed_at: Any) -> dict[str, Any]:
        resolved = await request.app.state.db.fetch_one(sql.RESOLVE, {
            "entity_uuid": entity_uuid, "legacy_id": legacy_id, "legacy_type": legacyType,
        })
        if resolved is None:
            raise NotFound(f"публикация {legacyId} не найдена")
        publication_id = resolved["id"]
        row = await request.app.state.db.fetch_one(sql.STATE, {"publication": publication_id})
        findings = await request.app.state.db.fetch_all(sql.POST_FINDINGS, {"publication": publication_id})
        return analysis_body(str(publication_id), dataset_revision, row, findings)

    # Ответ не зависит от загрузки замеров: теги «publications» здесь нет, иначе
    # каждое уведомление о новой порции данных помечало бы анализ несвежим.
    # Свежесть держит TTL записи — вывод отстаёт от анализа меньше минуты.
    return await serve(request, "publication-analysis", {
        "id": legacyId.lower(), "legacyType": legacyType,
    }, ANALYSIS_TAGS, build)


# Столько постов аккаунта вмещает окно отслеживания с запасом; таблица
# аккаунта показывает первые сто, а более старые страницы просят уровни с
# параметром before.
ACCOUNT_LEVELS_LIMIT = 1000


@router.get("/api/v1/accounts/{accountId}/anomaly-levels", tags=["Query"])
async def account_levels(accountId: str, request: Request,
                         before: Annotated[datetime | None, Query()] = None) -> Response:
    account = _uuid(accountId, "accountId")
    if before is not None and before.tzinfo is None:
        raise BadRequest("before должен содержать часовой пояс")

    async def build(dataset_revision: int, committed_at: Any) -> dict[str, Any]:
        rows = await request.app.state.db.fetch_all(sql.ACCOUNT_LEVELS, {
            "account": account, "limit": ACCOUNT_LEVELS_LIMIT, "before": before,
        })
        return levels_body(str(account), dataset_revision, rows)

    return await serve(request, "account-anomaly-levels", {
        "id": str(account), "before": before.isoformat() if before else "",
    }, ANALYSIS_TAGS, build)


# Профиль позднего отклика: названия — те же, что пишет модуль анализа
# (anomaly_analysis/v2/account_tail.py); совпадение проверяет тест.
TAIL_METHODOLOGY_VERSION = "account-tail-v1"
TAIL_LABELS = {0: "обычный для площадки", 1: "необычный", 2: "устойчиво необычный"}
TAIL_ABSTAINED = "недостаточно данных"
TAIL_HISTORY_DAYS = 28
TAIL_DISCLAIMER = ("Поздний отклик сравнивается с другими аккаунтами площадки. Необычный отклик "
                   "бывает и у живой увлечённой аудитории; сам по себе он не доказывает искусственное "
                   "происхождение активности или действия университета.")


@router.get("/api/v1/accounts/{accountId}/tail-profile", tags=["Query"])
async def account_tail_profile(accountId: str, request: Request) -> Response:
    account = _uuid(accountId, "accountId")

    async def build(dataset_revision: int, committed_at: Any) -> dict[str, Any]:
        rows = await request.app.state.db.fetch_all(sql.TAIL_PROFILE, {
            "account": account, "limit": TAIL_HISTORY_DAYS,
        })
        return tail_profile_body(str(account), dataset_revision, rows)

    return await serve(request, "account-tail-profile", {"id": str(account)}, ANALYSIS_TAGS, build)


def tail_profile_body(account_id: str, dataset_revision: int, rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Последний профиль и история отношения; аккаунт без профиля — «ещё не рассчитан»."""
    latest = rows[0] if rows else None
    status = None if latest is None else latest["status"]
    metrics = dict(latest["metrics"]) if latest is not None else None
    return {
        "accountId": account_id, "datasetRevision": dataset_revision,
        "status": "computed" if latest is not None else "pending",
        "computedFor": latest["computed_for"].isoformat() if latest is not None else None,
        "computedAt": dto.iso(latest["computed_at"]) if latest is not None else None,
        "platform": latest["platform"] if latest is not None else None,
        "level": status,
        "levelLabel": (TAIL_LABELS[status] if status is not None else TAIL_ABSTAINED) if latest is not None
        else NOT_ANALYZED,
        "abstainReason": latest["abstain_reason"] if latest is not None else None,
        "metrics": metrics,
        "history": [{"computedFor": row["computed_for"].isoformat(), "level": row["status"],
                     "ratio": (row["metrics"] or {}).get("ratio")} for row in reversed(rows)],
        "methodologyVersion": latest["method_version"] if latest is not None else TAIL_METHODOLOGY_VERSION,
        "disclaimer": TAIL_DISCLAIMER,
    }


def levels_body(account_id: str, dataset_revision: int, rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Уровень и пометка продвижения: признаки и качество читает страница поста."""
    return {
        "accountId": account_id, "datasetRevision": dataset_revision,
        "items": [{"publicationId": str(row["publication_id"]), "level": int(row["level"]),
                   "levelLabel": INSUFFICIENT_DATA if row.get("insufficient_data") and int(row["level"]) == 0 else LEVEL_LABELS[int(row["level"])],
                   "levelSymbol": NOT_ANALYZED_SYMBOL if row.get("insufficient_data") and int(row["level"]) == 0 else LEVEL_SYMBOLS[int(row["level"])],
                   "promotion": bool(row.get("promotion"))} for row in rows],
    }


def _promotion_body(
    row: dict[str, Any] | None,
    analyzed: bool,
    account_findings: list[dict[str, Any]],
) -> dict[str, Any] | None:
    """Постовой контекст продвижения ВК (ADR-019), с фоллбеком на аккаунтную находку."""
    if analyzed and row is not None and row.get("promotion_kind"):
        meta = dict(row.get("promotion_meta") or {})
        return {
            "kind": str(row["promotion_kind"]),
            "summary": str(meta.get("summary") or ""),
            "meta": meta,
        }
    for finding in account_findings:
        if finding.get("kind") == "promotion":
            return {
                "kind": "account_promotion",
                "summary": str(finding.get("summary") or finding.get("headline") or ""),
                "meta": dict(finding.get("metrics") or {}),
            }
    return None


def analysis_body(publication_id: str, dataset_revision: int, row: dict[str, Any] | None,
                  findings: list[dict[str, Any]] = ()) -> dict[str, Any]:
    """Тело ответа. Пост без анализа — не ошибка, а «ещё не проанализирован».

    `accountFindings` — аккаунтные находки, в которые входит пост. Уровень
    поста они не меняют: находка относится к аккаунту и считается отдельно.
    """
    analyzed = row is not None and row["analyzed_at"] is not None
    level = int(row["level"]) if analyzed else None
    insufficient = analyzed and level == 0 and "no_precise_metrics" in (row.get("quality") or {}).get("codes", [])
    account_findings = [finding_body(item) for item in findings]
    return {
        "publicationId": publication_id, "datasetRevision": dataset_revision,
        "status": "analyzed" if analyzed else "pending",
        "level": level,
        "levelLabel": INSUFFICIENT_DATA if insufficient else LEVEL_LABELS[level] if level is not None else NOT_ANALYZED,
        "levelSymbol": LEVEL_SYMBOLS[level] if level is not None and not insufficient else NOT_ANALYZED_SYMBOL,
        "originalLevel": int(row.get("original_level", level)) if analyzed else None,
        "recheckReason": row.get("recheck_reason") if analyzed else None,
        "recheckMethodVersion": row.get("recheck_method_version") if analyzed else None,
        "recheckEvidence": dict(row["recheck_evidence"]) if analyzed and row.get("recheck_evidence") else None,
        "signals": list(row["signals"]) if analyzed else [],
        "quality": dict(row["quality"]) if analyzed and row["quality"] else None,
        "analyzedAt": dto.iso(row["analyzed_at"]) if analyzed else None,
        "lagSeconds": row["lag_seconds"] if analyzed else None,
        "normVersion": row["norm_version_id"] if analyzed else None,
        "detectorVersions": dict(row["detector_versions"] or {}) if analyzed else {},
        "reviewStatus": row["review_status"] if row is not None else "unreviewed",
        "accountFindings": account_findings,
        "promotion": _promotion_body(row, analyzed, account_findings),
        "methodologyVersion": METHODOLOGY_VERSION, "disclaimer": DISCLAIMER,
    }


FINDINGS_DISCLAIMER = ("Аккаунтная находка — закономерность на многих постах относительно других аккаунтов "
                       "площадки. Она бывает и у живой аудитории с необычными привычками; сама по себе не "
                       "доказывает искусственное происхождение активности или действия университета.")


def finding_body(row: dict[str, Any]) -> dict[str, Any]:
    """Находка со словами, которые записало ночное задание; числа — без служебных полей."""
    metrics = dict(row["metrics"] or {})
    texts = {key: metrics.pop(key, None)
             for key in ("title", "headline", "summary", "statusLabel", "alternatives", "members", "figure")}
    return {
        "accountId": str(row["account_id"]), "accountUsername": row.get("account_username"),
        "kind": row["kind"], "platform": row["platform"], "status": int(row["status"]),
        "statusLabel": texts["statusLabel"], "title": texts["title"], "headline": texts["headline"],
        "summary": texts["summary"], "alternatives": texts["alternatives"], "figure": texts["figure"],
        "membersCount": texts["members"],
        "windowStart": row["window_start"].isoformat(), "windowEnd": row["window_end"].isoformat(),
        "computedAt": dto.iso(row["computed_at"]), "methodologyVersion": row["method_version"],
        "metrics": metrics,
    }


@router.get("/api/v1/accounts/{accountId}/anomaly-findings", tags=["Query"])
async def account_findings(accountId: str, request: Request) -> Response:
    account = _uuid(accountId, "accountId")

    async def build(dataset_revision: int, committed_at: Any) -> dict[str, Any]:
        rows = await request.app.state.db.fetch_all(sql.ACCOUNT_FINDINGS, {"account": account})
        return {"accountId": str(account), "datasetRevision": dataset_revision,
                "items": [finding_body(row) for row in rows], "disclaimer": FINDINGS_DISCLAIMER}

    return await serve(request, "account-anomaly-findings", {"id": str(account)}, ANALYSIS_TAGS, build)


@router.post("/api/v1/admin/publications/{publicationId}/anomaly-signals", tags=["Admin"])
async def create_manual_signal(
    publicationId: str, body: ManualSignal, request: Request,
    idempotency: Annotated[str, Header(alias="Idempotency-Key")],
    correlation: Annotated[str | None, Header(alias="X-Correlation-Id")] = None,
    user: Annotated[Principal, Depends(require_roles("ADMIN"))] = None,
    _csrf: Annotated[None, Depends(require_csrf)] = None,
) -> Response:
    publication = _uuid(publicationId, "publicationId")
    idempotency_id = _uuid(idempotency, "Idempotency-Key")
    correlation_id = _uuid(correlation, "X-Correlation-Id") if correlation else uuid.uuid4()
    values = {
        "publication": publication, "metric": body.metric, "severity": body.severity,
        "explanation": body.explanationCode, "start_at": body.suspiciousStartAt,
        "end_at": body.suspiciousEndAt,
        "evidence": json.dumps(body.evidence, ensure_ascii=False, separators=(",", ":")),
        "actor": user.username, "correlation": correlation_id,
        "idempotency": idempotency_id,
        "digest": _digest({"publicationId": publication, **body.model_dump()}),
    }
    try:
        row = await request.app.state.db.admin_fetch_one(sql.CREATE_MANUAL, values)
    except Exception as error:
        raise _command_error(error) from error
    return JSONResponse(row["result"], headers={"Cache-Control": "no-store",
                                                "X-Correlation-Id": str(correlation_id)})


@router.post("/api/v1/admin/anomaly-signals/{findingId}/reviews", tags=["Admin"])
async def append_review(
    findingId: str, body: Review, request: Request,
    idempotency: Annotated[str, Header(alias="Idempotency-Key")],
    correlation: Annotated[str | None, Header(alias="X-Correlation-Id")] = None,
    user: Annotated[Principal, Depends(require_roles("ADMIN"))] = None,
    _csrf: Annotated[None, Depends(require_csrf)] = None,
) -> Response:
    finding = _uuid(findingId, "findingId")
    idempotency_id = _uuid(idempotency, "Idempotency-Key")
    correlation_id = _uuid(correlation, "X-Correlation-Id") if correlation else uuid.uuid4()
    values = {
        "finding": finding, "decision": body.decision, "comment": body.privateComment,
        "actor": user.username, "correlation": correlation_id,
        "idempotency": idempotency_id,
        "digest": _digest({"findingId": finding, **body.model_dump()}),
    }
    try:
        row = await request.app.state.db.admin_fetch_one(sql.APPEND_REVIEW, values)
    except Exception as error:
        raise _command_error(error) from error
    return JSONResponse(row["result"], headers={"Cache-Control": "no-store",
                                                "X-Correlation-Id": str(correlation_id)})
