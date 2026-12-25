from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


class _ProfileModel(BaseModel):
    model_config = ConfigDict(extra="allow", coerce_numbers_to_str=True)


class Address(_ProfileModel):

    line1: str | None = None
    line2: str | None = None
    city: str | None = None
    state: str | None = None
    postal_code: str | None = None
    country: str | None = None


class Links(_ProfileModel):

    github: str | None = None
    linkedin: str | None = None
    portfolio: str | None = None


class Identity(_ProfileModel):

    first_name: str | None = None
    last_name: str | None = None
    preferred_name: str | None = None
    email: str | None = None
    phone: str | None = None
    address: Address = Field(default_factory=Address)
    links: Links = Field(default_factory=Links)


class EducationEntry(_ProfileModel):

    school: str | None = None
    degree: str | None = None
    major: str | None = None
    gpa: str | None = None
    gpa_scale: str | None = None
    start: str | None = None
    end: str | None = None
    location: str | None = None
    coursework: list[str] = Field(default_factory=list)


class ExperienceEntry(_ProfileModel):

    company: str | None = None
    title: str | None = None
    location: str | None = None
    start: str | None = None
    end: str | None = None
    current: bool | None = None
    highlights: list[str] = Field(default_factory=list)


class ProjectEntry(_ProfileModel):

    name: str | None = None
    description: str | None = None
    link: str | None = None
    highlights: list[str] = Field(default_factory=list)


class CertificationEntry(_ProfileModel):

    name: str | None = None
    issuer: str | None = None
    date: str | None = None
    link: str | None = None


class LanguageEntry(_ProfileModel):

    name: str | None = None
    proficiency: str | None = None


class SalaryExpectation(_ProfileModel):

    amount: float | int | str | None = None
    currency: str | None = None
    period: str | None = None


class Defaults(_ProfileModel):

    work_authorization: str | bool | None = None
    requires_sponsorship: str | bool | None = None
    notice_period: str | None = None
    earliest_start: str | None = None
    salary_expectation: SalaryExpectation = Field(default_factory=SalaryExpectation)
    willing_to_relocate: bool | str | None = None
    marketing_opt_in: bool | str | None = None
    eeo_preference: str | None = None
    phone_country_code: str | None = None


class ResumeDocument(_ProfileModel):

    name: str = ""
    path: str = ""
    tags: list[str] = Field(default_factory=list)


class Documents(_ProfileModel):

    default_resume: str | None = None
    resumes: list[ResumeDocument] = Field(default_factory=list)


class Profile(_ProfileModel):

    identity: Identity = Field(default_factory=Identity)
    education: list[EducationEntry] = Field(default_factory=list)
    experience: list[ExperienceEntry] = Field(default_factory=list)
    projects: list[ProjectEntry] = Field(default_factory=list)
    skills: list[str] = Field(default_factory=list)
    certifications: list[CertificationEntry] = Field(default_factory=list)
    languages: list[LanguageEntry] = Field(default_factory=list)
    defaults: Defaults = Field(default_factory=Defaults)
    documents: Documents = Field(default_factory=Documents)

    @field_validator("skills", mode="before")
    @classmethod
    def _normalise_skills(cls, value: Any) -> list[str]:
        if value is None:
            return []
        result: list[str] = []
        for item in value:
            if isinstance(item, dict):
                name = item.get("name") or item.get("skill") or item.get("title")
                if name is not None:
                    result.append(str(name))
            elif item is not None:
                result.append(str(item))
        return result

    @field_validator("languages", mode="before")
    @classmethod
    def _normalise_languages(cls, value: Any) -> list[Any]:
        if value is None:
            return []
        result: list[Any] = []
        for item in value:
            if isinstance(item, str):
                result.append({"name": item})
            else:
                result.append(item)
        return result


class AnswerEntry(_ProfileModel):

    question: str
    mode: Literal["fixed", "draft"] = "fixed"
    answer: str = ""
    variants: list[Any] = Field(default_factory=list)


class PortalNote(_ProfileModel):

    portal: str = ""
    note: str = ""


class AnswersFile(_ProfileModel):

    answers: list[AnswerEntry] = Field(default_factory=list)
    portal_notes: list[PortalNote] = Field(default_factory=list)


# --- Fill plan models -------------------------------------------------------


class FieldMapping(BaseModel):
    ref: str
    kind: Literal["text", "select", "radio", "checkbox", "file"]
    value: str | bool | None = None
    option_label: str | None = None
    confidence: float = Field(ge=0.0, le=1.0)
    source: str
    reason: str | None = None


class Question(BaseModel):
    ref: str | None = None
    label: str = ""
    question: str
    why: Literal["unknown", "sensitive", "ambiguous"]


class Skipped(BaseModel):
    ref: str | None = None
    label: str = ""
    reason: str


class PlannedAction(BaseModel):
    kind: Literal["click", "type"]
    ref: str
    value: str | None = None
    label: str = ""
    confidence: float = Field(ge=0.0, le=1.0, default=0.9)
    source: str = "user_reply"
    reason: str | None = None


class InlineReply(BaseModel):
    ref: str | None = None
    label: str = ""
    question: str = ""
    answer: str = ""


class FillPlan(BaseModel):
    fill: list[FieldMapping] = Field(default_factory=list)
    actions: list[PlannedAction] = Field(default_factory=list)
    questions: list[Question] = Field(default_factory=list)
    skipped: list[Skipped] = Field(default_factory=list)


class ExploredField(BaseModel):
    ref: str | None = None
    label: str = ""
    role: str = ""
    options: list[str] = Field(default_factory=list)
    current_value: str = ""
    context: str = ""
    notes: list[str] = Field(default_factory=list)
    suggested_profile_path: str | None = None


class UploadControlInfo(BaseModel):
    ref: str | None = None
    label: str = ""
    context: str = ""
    visible: bool = True
    notes: list[str] = Field(default_factory=list)


class ExplorationReport(BaseModel):
    page_summary: str = ""
    fields: list[ExploredField] = Field(default_factory=list)
    custom_controls: list[str] = Field(default_factory=list)
    upload_controls: list[UploadControlInfo] = Field(default_factory=list)
    hazards: list[str] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)


class FieldCheck(BaseModel):
    ref: str
    label: str = ""
    kind: str = ""
    expected: str = ""
    status: Literal["verified", "mismatch", "missing", "unverified"]
    detail: str = ""


class VerificationReport(BaseModel):
    checks: list[FieldCheck] = Field(default_factory=list)
    still_required: list[str] = Field(default_factory=list)
    page_errors: list[str] = Field(default_factory=list)
    skipped: list[Skipped] = Field(default_factory=list)
    questions: list[Question] = Field(default_factory=list)
    fill_errors: list[str] = Field(default_factory=list)

    @property
    def verified_count(self) -> int:
        return sum(1 for c in self.checks if c.status == "verified")

    @property
    def problem_count(self) -> int:
        return sum(1 for c in self.checks if c.status != "verified")
