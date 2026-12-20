"""Stable error taxonomy with localized, non-sensitive user messages."""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel


class ErrorCode(StrEnum):
    VALIDATION_ERROR = "VALIDATION_ERROR"
    PAYLOAD_TOO_LARGE = "PAYLOAD_TOO_LARGE"
    UNSUPPORTED_MEDIA_TYPE = "UNSUPPORTED_MEDIA_TYPE"
    CORRUPT_FILE = "CORRUPT_FILE"
    TOO_MANY_PAGES = "TOO_MANY_PAGES"
    STATE_INVALID = "STATE_INVALID"
    TIMEOUT = "TIMEOUT"
    RATE_LIMITED = "RATE_LIMITED"
    PROVIDER_UNAVAILABLE = "PROVIDER_UNAVAILABLE"
    PROVIDER_AUTH = "PROVIDER_AUTH"
    PROVIDER_NOT_FOUND = "PROVIDER_NOT_FOUND"
    PROVIDER_BAD_RESPONSE = "PROVIDER_BAD_RESPONSE"
    CONTENT_FILTERED = "CONTENT_FILTERED"
    PRIVACY_BLOCKED = "PRIVACY_BLOCKED"
    BUDGET_EXCEEDED = "BUDGET_EXCEEDED"
    LIVE_DISABLED = "LIVE_DISABLED"
    NOT_CONFIGURED = "NOT_CONFIGURED"
    INDEX_MISSING = "INDEX_MISSING"
    INDEX_MODE_MISMATCH = "INDEX_MODE_MISMATCH"
    NO_EVIDENCE = "NO_EVIDENCE"
    UNAUTHORIZED = "UNAUTHORIZED"
    INTERNAL_ERROR = "INTERNAL_ERROR"


HTTP_STATUS: dict[ErrorCode, int] = {
    ErrorCode.VALIDATION_ERROR: 422,
    ErrorCode.PAYLOAD_TOO_LARGE: 413,
    ErrorCode.UNSUPPORTED_MEDIA_TYPE: 415,
    ErrorCode.CORRUPT_FILE: 422,
    ErrorCode.TOO_MANY_PAGES: 422,
    ErrorCode.STATE_INVALID: 409,
    ErrorCode.TIMEOUT: 504,
    ErrorCode.RATE_LIMITED: 429,
    ErrorCode.PROVIDER_UNAVAILABLE: 503,
    ErrorCode.PROVIDER_AUTH: 502,
    ErrorCode.PROVIDER_NOT_FOUND: 502,
    ErrorCode.PROVIDER_BAD_RESPONSE: 502,
    ErrorCode.CONTENT_FILTERED: 422,
    ErrorCode.PRIVACY_BLOCKED: 422,
    ErrorCode.BUDGET_EXCEEDED: 429,
    ErrorCode.LIVE_DISABLED: 503,
    ErrorCode.NOT_CONFIGURED: 503,
    ErrorCode.INDEX_MISSING: 503,
    ErrorCode.INDEX_MODE_MISMATCH: 503,
    ErrorCode.NO_EVIDENCE: 404,
    ErrorCode.UNAUTHORIZED: 401,
    ErrorCode.INTERNAL_ERROR: 500,
}

MESSAGES: dict[ErrorCode, dict[str, str]] = {
    ErrorCode.VALIDATION_ERROR: {"en": "The request is invalid.", "he": "הבקשה אינה תקינה."},
    ErrorCode.PAYLOAD_TOO_LARGE: {"en": "The input is too large.", "he": "הקלט גדול מדי."},
    ErrorCode.UNSUPPORTED_MEDIA_TYPE: {
        "en": "Unsupported file type. Please upload a PDF or JPG.",
        "he": "סוג קובץ לא נתמך. יש להעלות PDF או JPG.",
    },
    ErrorCode.CORRUPT_FILE: {"en": "The file could not be read.", "he": "לא ניתן לקרוא את הקובץ."},
    ErrorCode.TOO_MANY_PAGES: {"en": "The document has too many pages.", "he": "במסמך יש יותר מדי עמודים."},
    ErrorCode.STATE_INVALID: {
        "en": "The conversation state is invalid. Please start a new conversation.",
        "he": "מצב השיחה אינו תקין. יש להתחיל שיחה חדשה.",
    },
    ErrorCode.TIMEOUT: {
        "en": "The operation timed out. Please try again.",
        "he": "הפעולה ארכה זמן רב מדי. נסו שוב.",
    },
    ErrorCode.RATE_LIMITED: {
        "en": "The AI service is busy. Please try again shortly.",
        "he": "שירות ה-AI עמוס כרגע. נסו שוב בעוד רגע.",
    },
    ErrorCode.PROVIDER_UNAVAILABLE: {
        "en": "The AI service is temporarily unavailable.",
        "he": "שירות ה-AI אינו זמין כרגע.",
    },
    ErrorCode.PROVIDER_AUTH: {
        "en": "The AI service configuration was rejected (authentication).",
        "he": "הגדרות שירות ה-AI נדחו (הזדהות).",
    },
    ErrorCode.PROVIDER_NOT_FOUND: {
        "en": "The configured AI deployment was not found.",
        "he": "ה-deployment שהוגדר לא נמצא.",
    },
    ErrorCode.PROVIDER_BAD_RESPONSE: {
        "en": "The AI service returned an unusable response.",
        "he": "שירות ה-AI החזיר תשובה לא שמישה.",
    },
    ErrorCode.CONTENT_FILTERED: {
        "en": "This request was blocked by the AI service's content safety filter. Please rephrase.",
        "he": "הבקשה נחסמה על ידי מסנן הבטיחות של שירות ה-AI. אנא נסחו מחדש.",
    },
    ErrorCode.PRIVACY_BLOCKED: {
        "en": "For your privacy, this input could not be sent to the AI model. Please rephrase.",
        "he": "לשמירה על פרטיותך, לא ניתן היה לשלוח את הקלט למודל. אנא נסחו מחדש.",
    },
    ErrorCode.BUDGET_EXCEEDED: {
        "en": "The configured live usage budget has been reached.",
        "he": "הגעתם למגבלת השימוש שהוגדרה.",
    },
    ErrorCode.LIVE_DISABLED: {
        "en": "Live Azure mode is not enabled.",
        "he": "מצב Azure חי אינו מופעל.",
    },
    ErrorCode.NOT_CONFIGURED: {"en": "The service is not configured.", "he": "השירות אינו מוגדר."},
    ErrorCode.INDEX_MISSING: {
        "en": "The knowledge index is missing. Build it first (see README).",
        "he": "אינדקס הידע חסר. יש לבנות אותו (ראו README).",
    },
    ErrorCode.INDEX_MODE_MISMATCH: {
        "en": "The knowledge index was built for a different AI mode (mock vs live). Restart the Chat service with "
        "KNOWLEDGE_INDEX_DIR pointing to the matching index (see README).",
        "he": "אינדקס הידע נבנה למצב AI אחר (mock מול live). יש להפעיל מחדש את שירות הצ׳אט עם KNOWLEDGE_INDEX_DIR "
        "שמצביע על האינדקס המתאים (ראו README).",
    },
    ErrorCode.NO_EVIDENCE: {"en": "No supporting information was found.", "he": "לא נמצא מידע תומך."},
    ErrorCode.UNAUTHORIZED: {"en": "Unauthorized.", "he": "אין הרשאה."},
    ErrorCode.INTERNAL_ERROR: {"en": "An unexpected error occurred.", "he": "אירעה שגיאה בלתי צפויה."},
}


def message_for(code: ErrorCode, locale: str = "en") -> str:
    return MESSAGES.get(code, MESSAGES[ErrorCode.INTERNAL_ERROR]).get(locale, MESSAGES[code]["en"])


class ServiceError(Exception):
    """Raised inside services; converted to a safe ErrorResponse. ``detail`` must never contain user data."""

    def __init__(self, code: ErrorCode, detail: str = "", *, retry_after: float | None = None):
        super().__init__(code.value)
        self.code = code
        self.detail = detail
        self.retry_after = retry_after

    @property
    def status(self) -> int:
        return HTTP_STATUS[self.code]


class ErrorBody(BaseModel):
    code: ErrorCode
    message: str
    message_he: str
    detail: str = ""
    requestId: str = ""


class ErrorResponse(BaseModel):
    error: ErrorBody
