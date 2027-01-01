# Derived from SmartPI 0.6.0 (https://github.com/KipK/vtherm_smartpi), Apache License 2.0; modified for FloorPredict.
"""Factory for the FloorPredict proportional algorithm plugin."""
from __future__ import annotations

from vtherm_api.interfaces import (
    InterfacePropAlgorithmFactory,
    InterfacePropAlgorithmHandler,
    InterfaceThermostatRuntime,
)

from .const import PROP_FUNCTION_FLOORPREDICT
from .handler import FloorPredictHandler


class FloorPredictHandlerFactory(InterfacePropAlgorithmFactory):
    """Create FloorPredict handlers for VTherm runtime thermostats."""

    @property
    def name(self) -> str:
        return PROP_FUNCTION_FLOORPREDICT

    def create(self, thermostat: InterfaceThermostatRuntime) -> InterfacePropAlgorithmHandler:
        return FloorPredictHandler(thermostat)
