"""Unified domain errors and registered error codes."""

from __future__ import annotations

import uuid
from typing import Any

# Database / migration
ERR_DB_MIGRATION = "GM-DB-0001"

# Save paths and snapshots
ERR_SAVE_INVALID_PATH = "GM-SAVE-0001"
ERR_SAVE_DUPLICATE_PATH = "GM-SAVE-0002"
ERR_SAVE_PATH_UNAVAILABLE = "GM-SAVE-0003"
ERR_SAVE_SNAPSHOT_CREATE = "GM-SAVE-0004"
ERR_SAVE_RESTORE = "GM-SAVE-0005"
ERR_SAVE_SNAPSHOT_MISSING = "GM-SAVE-0006"
ERR_SAVE_ARCHIVE_UNSAFE = "GM-SAVE-0007"

# Full library backup / import
ERR_BACKUP_INVALID_ZIP = "GM-BAK-0001"
ERR_BACKUP_INVALID_MANIFEST = "GM-BAK-0002"
ERR_BACKUP_EXPORT = "GM-BAK-0003"
ERR_BACKUP_IMPORT = "GM-BAK-0004"
ERR_BACKUP_GAME_RUNNING = "GM-BAK-0005"
ERR_BACKUP_UNSAFE_ARCHIVE = "GM-BAK-0006"

# Executable relocation
ERR_PATH_MISSING = "GM-PATH-0001"
ERR_PATH_INVALID = "GM-PATH-0002"
ERR_PATH_CONFLICT = "GM-PATH-0003"

# Annual report data service
ERR_ANNUAL_REPORT = "GM-ANN-0001"
ERR_ANNUAL_YEAR = "GM-ANN-0002"

# Annual report AI summary service
ERR_ANNUAL_AI_CONFIG = "GM-AAI-0001"
ERR_ANNUAL_AI_REQUEST = "GM-AAI-0002"
ERR_ANNUAL_AI_DATA = "GM-AAI-0003"

# Annual report PDF export service
ERR_ANNUAL_PDF_RENDER = "GM-APDF-0001"
ERR_ANNUAL_PDF_WRITE = "GM-APDF-0002"

# Annual report UI fallback
ERR_ANNUAL_UI = "GM-UI-0001"

# System fallback
ERR_SYS_UNEXPECTED = "GM-SYS-0001"

#: All error codes registered in plan/dev-spec.md.
ERROR_CODES: tuple[str, ...] = (
    ERR_DB_MIGRATION,
    ERR_SAVE_INVALID_PATH,
    ERR_SAVE_DUPLICATE_PATH,
    ERR_SAVE_PATH_UNAVAILABLE,
    ERR_SAVE_SNAPSHOT_CREATE,
    ERR_SAVE_RESTORE,
    ERR_SAVE_SNAPSHOT_MISSING,
    ERR_SAVE_ARCHIVE_UNSAFE,
    ERR_BACKUP_INVALID_ZIP,
    ERR_BACKUP_INVALID_MANIFEST,
    ERR_BACKUP_EXPORT,
    ERR_BACKUP_IMPORT,
    ERR_BACKUP_GAME_RUNNING,
    ERR_BACKUP_UNSAFE_ARCHIVE,
    ERR_PATH_MISSING,
    ERR_PATH_INVALID,
    ERR_PATH_CONFLICT,
    ERR_ANNUAL_REPORT,
    ERR_ANNUAL_YEAR,
    ERR_ANNUAL_AI_CONFIG,
    ERR_ANNUAL_AI_REQUEST,
    ERR_ANNUAL_AI_DATA,
    ERR_ANNUAL_PDF_RENDER,
    ERR_ANNUAL_PDF_WRITE,
    ERR_ANNUAL_UI,
    ERR_SYS_UNEXPECTED,
)


class GalManagerError(Exception):
    """Domain error carrying a registered error code and diagnostic context."""

    def __init__(
        self,
        error_code: str,
        message: str,
        *,
        stage: str = "",
        request_id: str | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        self.error_code = str(error_code)
        self.message = str(message)
        self.stage = str(stage or "unknown")
        self.request_id = str(request_id or uuid.uuid4().hex)
        self.details: dict[str, Any] = dict(details or {})
        super().__init__(self.message)

    def __str__(self) -> str:
        return f"{self.message}（{self.error_code}）"

    def to_dict(self) -> dict[str, Any]:
        return {
            "error_code": self.error_code,
            "message": self.message,
            "stage": self.stage,
            "request_id": self.request_id,
            "details": dict(self.details),
        }


def make_error(
    error_code: str,
    message: str,
    *,
    stage: str = "",
    details: dict[str, Any] | None = None,
    request_id: str | None = None,
) -> GalManagerError:
    """Build a :class:`GalManagerError` with a fresh request id by default."""
    return GalManagerError(
        error_code,
        message,
        stage=stage,
        request_id=request_id,
        details=details,
    )
