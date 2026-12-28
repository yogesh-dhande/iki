"""Typed builders for the data in each signed notification (ADRs 0031 and 0394).

Only declared fields leave Iki. A deployment upgrade never changes a subscriber's
selection. Keep the preceding builders through the reader overlap.
"""

from typing import Any, Literal

from pydantic import BaseModel, Field


class HookId(BaseModel):
    id: str


class HookActor(HookId):
    name: str


class HookUser(HookActor):
    kind: Literal["person", "service"]
    active: bool


class HookReported(BaseModel):
    software: str | None
    model: str | None


class HookAgent(BaseModel):
    client_id: str
    name: str
    grant: str | None
    mcp_session: str | None
    reported: HookReported


class HookTeamRef(HookId):
    name: str
    slug: str


class HookTeam(HookTeamRef):
    archived: bool


class HookProject(HookTeam):
    team: HookTeamRef
    allow_sharing: bool
    created_at: str | None


class HookData(BaseModel):
    actor: HookActor | None
    agent: HookAgent | None

    @classmethod
    def build(cls, data: dict[str, Any]) -> dict[str, Any]:
        """Project onto the documented fields, including nested objects."""
        return cls.model_validate(data).model_dump(mode="json", by_alias=True, exclude_unset=True)


class HookSubscription(HookId):
    events: list[str]


class HookPing(HookData):
    webhook: HookSubscription
    project: HookProject | None = None


class HookProjectEvent(HookData):
    project: HookProject


class HookProjectEdit(HookProjectEvent):
    changed_fields: list[str]


class HookTeamEvent(HookData):
    team: HookTeam


class HookTeamEdit(HookTeamEvent):
    changed_fields: list[str]


class HookTeamMember(HookTeamEvent):
    user: HookUser


class HookUserEvent(HookData):
    user: HookUser


class HookOrgRole(HookUserEvent):
    role: str


class HookMember(BaseModel):
    type: Literal["user", "team", "unknown"]
    team: HookTeam | None = None
    user: HookUser | None = None


class HookMembership(HookProjectEvent):
    member: HookMember
    role: str | None


class HookRoleChange(HookMembership):
    previous_role: str | None


class HookRemoval(HookMembership):
    lab_roles: list[str]


class HookLabel(BaseModel):
    name: str
    label: str


class HookLabRole(HookProjectEvent):
    member: HookMember
    lab_role: HookLabel


class HookRecordRef(HookId):
    hrid: str


class HookEntity(HookRecordRef):
    type: str
    revision: int
    owner_project: HookId
    archived: bool
    entry: HookId | None


class HookEntry(HookRecordRef):
    type: str
    revision: int
    registry: HookId
    superseded: bool


class HookEntryRevision(BaseModel):
    number: int
    kind: str
    changed_fields: list[str]


class HookRevision(HookEntryRevision):
    via: str


class HookEntryEvent(HookData):
    """Read disclosed reasons at GET /entries/{ref}/revisions/{number}."""

    entry: HookEntry
    revision: HookEntryRevision
    replacement: HookRecordRef | None = None


class HookEntityEvent(HookData):
    entity: HookEntity
    revision: HookRevision = Field(
        description="Read the reason with GET /entities/{ref}/revisions/{number}."
    )


class HookTransition(BaseModel):
    field: HookLabel
    before: HookLabel | None = Field(alias="from")
    to: HookLabel | None


class HookStateChange(HookEntityEvent):
    state: HookTransition


class HookLink(HookProjectEvent):
    entity: HookEntity


class HookAssignment(HookLink):
    field: str
    label: str
    added: list[HookUser]
    removed: list[HookUser]
    revision: int
    group: str | None


class HookRuleHold(HookId):
    rule: str
    label: str
    reviewed_by: list[str]
    revision: int
    held_at: str | None
    reviewed_at: str | None


class HookOccurrence(HookId):
    revision: int
    entry_revision: int | None


class HookHoldReview(HookData):
    entity: HookEntity
    hold: HookRuleHold


class HookHeld(HookHoldReview):
    occurrence: HookOccurrence


class HookMovement(HookData):
    entity: HookEntity
    kind: str


class HookQuantity(BaseModel):
    value: str
    unit: str


class HookAmount(HookMovement):
    """Project subscriptions also receive the movement details and visible counterpart."""

    purpose: Literal["routine", "qa_sampling"] | None = None
    change: str | None = None
    balance: str | None = None
    unit: str | None = None
    given: HookQuantity | None = None
    counterpart: str | None = None
    operation: str | None = None


class HookPlace(BaseModel):
    container: str
    hrid: str | None
    position: str | None


class HookStorage(HookMovement):
    """Project subscriptions also receive visible endpoints, custody and operation."""

    location_event: str = Field(
        description="Find this ID in GET /entities/{ref}/location/events to read the reason."
    )
    before: HookPlace | None = Field(None, alias="from")
    to: HookPlace | None = None
    custodian: str | None = None
    operation: str | None = None


class HookRun(HookRecordRef):
    action: str


class HookRunEnded(HookData):
    run: HookRun
    project: HookId
    status: Literal["succeeded", "failed", "cancelled", "timed_out", "rejected", "declined"]
    error_code: str | None


class HookWorkflowRun(HookRecordRef):
    workflow: str


class HookWorkflowEnded(HookData):
    workflow_run: HookWorkflowRun
    project: HookId
    status: Literal["succeeded", "failed", "cancelled"]
    error_code: str | None


class HookImport(HookProjectEvent):
    run: HookRun
    created: int
    updated: int
    reused: int
    registered: int


class HookBundle(HookProjectEvent):
    import_id: str = Field(
        alias="import", description="Read the import and its reason with GET /imports/{id}."
    )
    bundle: str
    sha256: str
    source_deployment: str
    created: int
    registered: int
    updated: int
    revisions: int
    entry_revisions: int
    files: int
    placeholders: int
    runs: int
    apps_renamed: int
    signatures: int
    breaking: int
    held: int
    members: dict[str, dict[str, int]]
    waiting: dict[str, int]


class HookNamedProject(HookId):
    name: str


class HookRequest(HookLink):
    asking_project: HookNamedProject
    service: HookNamedProject
    sent: list[HookId]


class HookResult(HookLink):
    service: HookNamedProject
    request: HookRecordRef


class HookReceipt(HookLink):
    receipt: HookId
    service: HookNamedProject
    outcomes: dict[str, int]


class HookReconciliation(HookData):
    entity: HookEntity
    reconciliation: str
    findings: dict[str, int]
    moved: int
    operation: str


class HookBudgetScope(BaseModel):
    kind: Literal["organization", "team", "project"]
    project: HookProject | None = None
    team: HookTeam | None = None


class HookBudget(HookId):
    scope: HookBudgetScope


class HookThreshold(HookData):
    budget: HookBudget
    threshold: int
    month: str
    spent: str
    amount: str
    currency: str
    enforce: bool


class HookAlert(BaseModel):
    code: str
    severity: Literal["warning", "critical"]
    message: str


class HookHealth(HookData):
    conditions: list[HookAlert]
    active: list[HookAlert]
