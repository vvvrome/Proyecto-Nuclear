from typing import TYPE_CHECKING

from nuclear_sim.safety.incident import Incident

from .models import TelemetryReading

if TYPE_CHECKING:
    from nuclear_sim.plant.simulation import PlantState


class TelemetryCollector:
    """Convierte el estado de la planta en lecturas de telemetría."""

    def __init__(self) -> None:
        self.readings: list[TelemetryReading] = []
        self.incidents: list[Incident] = []
        self._open_scram_failure: Incident | None = None

    def reset(self) -> None:
        """Elimina las lecturas de telemetría de la simulación actual."""

        self.readings.clear()
        self.incidents.clear()
        self._open_scram_failure = None

    def collect(self, state: "PlantState") -> list[TelemetryReading]:
        timestamp = state.time_s

        readings: list[TelemetryReading] = []

        def add(variable: str, value: float | None, unit: str) -> None:
            if value is not None:
                readings.append(
                    TelemetryReading(
                        timestamp_s=timestamp,
                        variable=variable,
                        value=value,
                        unit=unit,
                    )
                )

        add("reactor_power", state.power_mw, "MW")
        add("reactor_temperature", state.temperature_k, "K")
        add("electrical_power", state.electrical_power_mw, "MW")
        add("auxiliary_power", state.auxiliary_power_mw, "MW")
        add("net_electrical_power", state.net_electrical_power_mw, "MW")
        add("external_reactivity", state.external_reactivity, "delta_k_over_k")
        add("control_reactivity", state.control_reactivity, "delta_k_over_k")
        add("openmc_reactivity", state.openmc_reactivity, "delta_k_over_k")
        add(
            "temperature_reactivity",
            state.temperature_reactivity,
            "delta_k_over_k",
        )
        add("total_reactivity", state.total_reactivity, "delta_k_over_k")
        add("neutron_population", state.neutron_population, "fraction")
        add("transferred_power", state.transferred_power_mw, "MW")
        add("lost_thermal_power", state.lost_thermal_power_mw, "MW")
        add("useful_thermal_power", state.useful_thermal_power_mw, "MW")
        add(
            "coolant_outlet_temperature",
            state.coolant_outlet_temperature_k,
            "K",
        )
        add("steam_power", state.steam_power_mw, "MW")
        add("mechanical_power", state.mechanical_power_mw, "MW")
        add("turbine_speed", state.turbine_speed_rpm, "rpm")
        add("rejected_heat", state.rejected_heat_mw, "MW")
        add("condensed_heat", state.condensed_heat_mw, "MW")
        add(
            "condenser_outlet_temperature",
            state.condenser_outlet_temperature_k,
            "K",
        )
        add("pump_hydraulic_power", state.pump_hydraulic_power_mw, "MW")

        if state.scram_requested is True:
            add("reactor_model_power", state.reactor_power_mw, "MW")
            add(
                "reactor_dynamics_power",
                state.reactor_dynamics_power_mw,
                "MW",
            )
            for variable, value in (
                ("reactor_scram_confirmed", state.reactor_scram_confirmed),
                (
                    "reactor_dynamics_scram_confirmed",
                    state.reactor_dynamics_scram_confirmed,
                ),
                ("scram_requested", state.scram_requested),
                ("scram_complete", state.scram_complete),
                ("scram_partial", state.scram_partial),
            ):
                if value is not None:
                    add(variable, float(value), "boolean")

        if state.scram_requested is True and state.scram_status is not None:
            add(
                "scram_failed",
                float(state.scram_status == "failed"),
                "boolean",
            )
            add(
                "scram_reset_failed",
                float(state.scram_status == "reset_failed"),
                "boolean",
            )
            add(
                "scram_resetting",
                float(state.scram_status == "resetting"),
                "boolean",
            )
            add(
                "plant_shutdown",
                float(state.reactor_status == "shutdown"),
                "boolean",
            )

        self.readings.extend(readings)
        self._collect_scram_failure(state)

        return readings

    def _collect_scram_failure(self, state: "PlantState") -> None:
        failure_reason = state.scram_failure_reason
        if failure_reason:
            if self._open_scram_failure is None:
                self._open_scram_failure = Incident(
                    timestamp_s=state.time_s,
                    name="SCRAM coordinado incompleto",
                    severity="critical",
                    message=failure_reason,
                    source="ScramCoordinator",
                    status="open",
                )
                self.incidents.append(self._open_scram_failure)
            return

        if self._open_scram_failure is not None:
            active = self._open_scram_failure
            self.incidents.append(
                Incident(
                    timestamp_s=state.time_s,
                    name=active.name,
                    severity=active.severity,
                    message=active.message,
                    source=active.source,
                    status="resolved",
                )
            )
            self._open_scram_failure = None
