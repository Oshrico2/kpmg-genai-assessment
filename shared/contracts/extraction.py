"""Exact canonical output contract for Part 1 (35 string leaves) and the separate validation report.

The canonical object mirrors the assignment README byte-for-byte in key names and nesting. Validation metadata is
NEVER added to it; it travels in ``ExtractResponse.validation``.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

_STRICT = ConfigDict(extra="forbid", strict=True)


class DateParts(BaseModel):
    model_config = _STRICT
    day: str = ""
    month: str = ""
    year: str = ""


class Address(BaseModel):
    model_config = _STRICT
    street: str = ""
    houseNumber: str = ""
    entrance: str = ""
    apartment: str = ""
    city: str = ""
    postalCode: str = ""
    poBox: str = ""


class MedicalInstitutionFields(BaseModel):
    model_config = _STRICT
    healthFundMember: str = ""
    natureOfAccident: str = ""
    medicalDiagnoses: str = ""


class CanonicalForm(BaseModel):
    """The exact JSON object required by the assignment. Field order matches the README."""

    model_config = _STRICT
    lastName: str = ""
    firstName: str = ""
    idNumber: str = ""
    gender: str = ""
    dateOfBirth: DateParts = Field(default_factory=DateParts)
    address: Address = Field(default_factory=Address)
    landlinePhone: str = ""
    mobilePhone: str = ""
    jobType: str = ""
    dateOfInjury: DateParts = Field(default_factory=DateParts)
    timeOfInjury: str = ""
    accidentLocation: str = ""
    accidentAddress: str = ""
    accidentDescription: str = ""
    injuredBodyPart: str = ""
    signature: str = ""
    formFillingDate: DateParts = Field(default_factory=DateParts)
    formReceiptDateAtClinic: DateParts = Field(default_factory=DateParts)
    medicalInstitutionFields: MedicalInstitutionFields = Field(default_factory=MedicalInstitutionFields)


def empty_form() -> dict[str, Any]:
    return CanonicalForm().model_dump()


def leaf_paths(obj: dict[str, Any] | None = None, prefix: str = "") -> list[str]:
    """Dotted paths of all terminal fields in canonical order (35 for the canonical form)."""
    obj = empty_form() if obj is None else obj
    out: list[str] = []
    for key, value in obj.items():
        path = f"{prefix}.{key}" if prefix else key
        if isinstance(value, dict):
            out.extend(leaf_paths(value, path))
        else:
            out.append(path)
    return out


def get_leaf(obj: dict[str, Any], path: str) -> Any:
    cur: Any = obj
    for part in path.split("."):
        cur = cur[part]
    return cur


def set_leaf(obj: dict[str, Any], path: str, value: Any) -> None:
    parts = path.split(".")
    cur = obj
    for part in parts[:-1]:
        cur = cur[part]
    cur[parts[-1]] = value


class FieldStatus(StrEnum):
    EXTRACTED = "extracted"  # non-empty, every part traced to OCR evidence, format OK
    EXTRACTED_WITH_WARNING = "extracted_with_warning"  # faithful value present but format/checksum warning
    EMPTY_NO_EVIDENCE = "empty_no_evidence"  # nothing trustworthy found -> ""
    REJECTED_UNSUPPORTED = "rejected_unsupported"  # model proposed a value not traceable to evidence -> ""


class FieldReport(BaseModel):
    path: str
    status: FieldStatus
    evidence_refs: list[str] = Field(default_factory=list)
    min_ocr_confidence: float | None = None
    warnings: list[str] = Field(default_factory=list)


class ValidationReport(BaseModel):
    schema_valid: bool
    total_fields: int
    filled_fields: int
    empty_fields: int
    fields_with_warnings: int
    rejected_values: int
    fields: list[FieldReport]
    warnings: list[str] = Field(default_factory=list)
    ocr: dict[str, Any] = Field(default_factory=dict)
    model_route: dict[str, Any] = Field(default_factory=dict)
    note: str = (
        "Runtime checks verify structure, evidence traceability and formats. They are not a measured accuracy "
        "score; accuracy is measured offline against labeled ground truth (see docs/EVALUATION.md)."
    )


class ExtractResponse(BaseModel):
    requestId: str
    mode: str
    data: dict[str, Any]
    validation: ValidationReport
