from __future__ import annotations

from decimal import Decimal
from typing import Dict, List, Optional, Union
from uuid import UUID

from pydantic import BaseModel, Field, constr, root_validator

ScalarInput = Union[bool, int, float, Decimal, str]
ContractIdentifier = constr(min_length=1)


class ComputedLineItemInput(BaseModel):
    source_item_id: UUID
    quantity: Decimal
    unit: constr(min_length=1)
    unit_price: Optional[Decimal] = None
    total_price: Decimal
    inputs: Dict[str, ScalarInput] = Field(default_factory=dict)
    # Hidden compatibility field for legacy stored payloads; public submit rejects it.
    item_key: Optional[constr(min_length=1)] = Field(default=None, exclude=True)

    class Config:
        extra = "forbid"
        smart_union = True


class ComputedPayload(BaseModel):
    line_items: List[ComputedLineItemInput] = Field(..., min_items=1)
    measurements: Dict[str, ScalarInput]
    quantities: Dict[str, ScalarInput] = Field(default_factory=dict)
    totals: Dict[str, ScalarInput]
    # Hidden compatibility field for legacy stored payloads; public submit rejects it.
    currency: Optional[constr(min_length=3, max_length=3)] = Field(default=None, exclude=True)

    class Config:
        extra = "forbid"
        smart_union = True


class ClientContext(BaseModel):
    formula_engine: constr(min_length=1)
    formula_engine_version: constr(min_length=1)
    client_calculation_checksum: constr(min_length=1)

    class Config:
        extra = "forbid"
        smart_union = True


class ComputedSystemSubmitRequest(BaseModel):
    subchild_id: UUID
    inputs: Dict[str, ScalarInput]
    computed_payload: ComputedPayload
    client_context: ClientContext
    # Hidden compatibility fields; public route parsing rejects them on the approved surface.
    candidate_token: Optional[constr(min_length=16)] = Field(default=None, exclude=True)
    terminal_subchild_id: Optional[ContractIdentifier] = Field(default=None, exclude=True)

    @root_validator
    def validate_payload_presence(cls, values):
        payload = values.get("computed_payload")
        if payload is None or not payload.line_items:
            raise ValueError("computed_payload.line_items is required")
        return values

    class Config:
        extra = "forbid"
        smart_union = True


class ComputedSystemReadModel(BaseModel):
    computed_system_id: ContractIdentifier
    cart_id: ContractIdentifier
    subchild_id: ContractIdentifier
    inputs: Dict[str, ScalarInput] = Field(default_factory=dict)
    computed_payload: ComputedPayload
    created_at: ContractIdentifier
    catalog_snapshot_id: Optional[str] = Field(default=None, exclude=True)

    class Config:
        orm_mode = True
        extra = "forbid"
        smart_union = True


PHASE00_PROJECT_COMPUTED_SYSTEM_BLOCK_TRACE = (
    {
        "block": "Request model",
        "artifact": "ComputedSystemSubmitRequest",
        "phase": "phase02.02",
    },
    {
        "block": "Request model",
        "artifact": "ComputedPayload",
        "phase": "phase02.02",
    },
    {
        "block": "Request model",
        "artifact": "ClientContext",
        "phase": "phase02.02",
    },
    {
        "block": "Read model",
        "artifact": "ComputedSystemReadModel",
        "phase": "phase02.02",
    },
    {
        "block": "Write model",
        "artifact": "CartComputedPersistenceBoundary",
        "phase": "phase02.02",
    },
    {
        "block": "Error model",
        "artifact": "ComputedSystemContractErrorEnvelope",
        "phase": "phase02.02",
    },
    {
        "block": "Source-of-truth policy",
        "artifact": "CartComputedAuthorityBoundary",
        "phase": "phase02.02",
    },
    {
        "block": "Reuse matrix",
        "artifact": "ComputedValidatorReuseDecision",
        "phase": "phase02.02",
    },
    {
        "block": "Validation checklist",
        "artifact": "CandidateTokenBindingGate",
        "phase": "phase02.02",
    },
)
