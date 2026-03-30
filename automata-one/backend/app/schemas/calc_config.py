from typing import Optional, List, Literal, Dict, Any
from pydantic import BaseModel, Field


class VariableDefinition(BaseModel):
    key: str
    label: str
    type: Literal["number"] = "number"
    unit: Optional[str] = None
    defaultValue: Optional[float] = None
    min: Optional[float] = None
    max: Optional[float] = None
    step: Optional[float] = None
    required: bool = False


class NamedFormulaDefinition(BaseModel):
    key: str
    expression: str
    enabled: bool = True
    description: Optional[str] = None


class ValidationRule(BaseModel):
    id: str
    scope: Literal["cart", "system_variant", "profile", "glass", "material"] = "system_variant"
    message: str
    severity: Literal["error", "warning"] = "error"
    expression: Optional[str] = None
    meta: Optional[Dict[str, Any]] = None


class VariantCalcConfig(BaseModel):
    version: Literal[1] = 1
    variables: List[VariableDefinition] = Field(default_factory=list)
    formulas: List[NamedFormulaDefinition] = Field(default_factory=list)
    validation_rules: List[ValidationRule] = Field(default_factory=list)
