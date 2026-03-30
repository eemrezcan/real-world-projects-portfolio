from __future__ import annotations

import logging
from typing import Optional

from .adetli import AdetliStrategy
from .base import BaseMaterialStrategy
from .metreli import MetreliStrategy
from .optimizasyonlu import OptimizasyonluStrategy

logger = logging.getLogger(__name__)

STRATEGY_REGISTRY: dict[str, type[BaseMaterialStrategy]] = {
    "adetli": AdetliStrategy,
    "metreli": MetreliStrategy,
    "optimizasyonlu": OptimizasyonluStrategy,
}

OPTIMIZATION_ENGINE_REGISTRY: dict[str, Optional[str]] = {
    "adetli": None,
    "metreli": None,
    "optimizasyonlu": "bfd_material",
}

PROFILE_OPTIMIZATION_ENGINE = "bfd_profile"


def normalize_strategy_mode(mode_value: object, *, birim: object = None) -> str:
    raw = str(mode_value or "").strip().lower()
    if raw in {"", "none", "null"}:
        return "adetli"

    mapping = {
        "adetli": "adetli",
        "olculu": "metreli",
        "metreli": "metreli",
        "optimizasyonlu": "optimizasyonlu",
    }
    normalized = mapping.get(raw)
    if normalized is not None:
        return normalized

    birim_value = str(birim or "").strip().upper()
    if birim_value == "M":
        logger.warning("Unknown strategy mode '%s'; falling back to 'metreli'", raw)
        return "metreli"

    logger.warning("Unknown strategy mode '%s'; falling back to 'adetli'", raw)
    return "adetli"


def get_strategy(calculation_mode: str) -> BaseMaterialStrategy:
    cls = STRATEGY_REGISTRY.get(calculation_mode)
    if cls is None:
        raise ValueError(f"Unknown strategy mode: {calculation_mode}")
    return cls()


def get_optimization_engine(calculation_mode: object, *, birim: object = None) -> Optional[str]:
    normalized = normalize_strategy_mode(calculation_mode, birim=birim)
    return OPTIMIZATION_ENGINE_REGISTRY.get(normalized)
