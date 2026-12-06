from dataclasses import dataclass
from threading import RLock
from typing import Callable

from nuclear_sim.plant.composition import PlantCompositionBound
from nuclear_sim.plant.reactor import Reactor
from nuclear_sim.plant.reactor_dynamics import ReactorDynamics
from nuclear_sim.plant.scram import ScramCoordinator
from nuclear_sim.safety.alarm import Alarm
from nuclear_sim.safety.controller import SafetyController
from nuclear_sim.safety.emergency import EmergencySystem
from nuclear_sim.safety.incident import Incident
from nuclear_sim.safety.system import SafetyAssessment, SafetySystem


@dataclass(frozen=True)
class SafetyIntegrationState:
    """Estado combinado, incluidas alarmas e incidentes de datos inválidos."""

    assessment: SafetyAssessment
    alarms: tuple[Alarm, ...]
    incidents: tuple[Incident, ...]
    emergency_active: bool


class SafetyIntegration(PlantCompositionBound):
    """Integra evaluación, alarmas, incidentes y respuesta de emergencia.

    INVALID genera su propia alarma e incidente sin solicitar SCRAM. Si una
    variable válida está CRITICAL en la misma evaluación, esa condición
    conserva prioridad y sí solicita SCRAM. INVALID se representa en la
    evaluación, alarma e incidente; nunca se sustituye por una medición cero
    en PlantState o TelemetryCollector.
    """

    _composition_fields = frozenset(
        {"reactor", "safety_system", "controller", "emergency_system"}
    )

    def __init__(
        self,
        reactor: Reactor,
        safety_system: SafetySystem,
        reactor_dynamics: ReactorDynamics | None = None,
    ) -> None:
        self.reactor = reactor
        self.safety_system = safety_system
        self.controller = SafetyController(reactor, reactor_dynamics)
        self.emergency_system = EmergencySystem(
            reactor,
            self.controller.scram_coordinator,
        )
        self._lock = RLock()

        self._active_incidents: dict[tuple[str, str], Incident] = {}

    def evaluate(
        self,
        values: dict[str, object],
        timestamp_s: float = 0.0,
    ) -> SafetyIntegrationState:
        with self._lock:
            return self._evaluate(values, timestamp_s)

    def _evaluate(
        self,
        values: dict[str, object],
        timestamp_s: float,
    ) -> SafetyIntegrationState:
        """Evalúa la planta y aplica las respuestas de seguridad."""

        self._require_shared_scram_coordinator()
        assessment = self.safety_system.evaluate(values)

        alarms: list[Alarm] = []
        incidents: list[Incident] = []

        for name, status in assessment.results.items():
            if status == "critical":
                alarms.append(
                    Alarm(
                        name=name,
                        severity="critical",
                        message=f"{name} ha superado el límite crítico.",
                    )
                )
                incidents.extend(
                    self._resolve_incidents(
                        name,
                        timestamp_s,
                        severities={"invalid"},
                    )
                )
                critical_key = (name, "critical")
                warning_key = (name, "warning")
                active_critical = self._active_incidents.get(critical_key)
                active_warning = self._active_incidents.pop(warning_key, None)
                if active_critical is not None:
                    incidents.append(active_critical)
                elif active_warning is not None:
                    incidents.append(
                        Incident(
                            timestamp_s=timestamp_s,
                            name=active_warning.name,
                            severity=active_warning.severity,
                            message=active_warning.message,
                            source=active_warning.source,
                            status="resolved",
                        )
                    )
                    incident = Incident(
                        timestamp_s=active_warning.timestamp_s,
                        name=name,
                        severity="critical",
                        message=f"{name} ha superado el límite crítico.",
                        source=active_warning.source,
                    )
                    self._active_incidents[critical_key] = incident
                    incidents.append(incident)
                else:
                    incidents.append(
                        self._get_or_create_incident(
                            name,
                            "critical",
                            f"{name} ha superado el límite crítico.",
                            timestamp_s,
                        )
                    )
            elif status == "warning":
                alarms.append(
                    Alarm(
                        name=name,
                        severity="warning",
                        message=f"{name} ha superado el límite de aviso.",
                    )
                )
                incidents.extend(
                    self._resolve_incidents(
                        name,
                        timestamp_s,
                        severities={"invalid"},
                    )
                )
                active_critical = self._active_incidents.get(
                    (name, "critical")
                )
                if active_critical is not None:
                    incidents.append(active_critical)
                else:
                    incidents.append(
                        self._get_or_create_incident(
                            name,
                            "warning",
                            f"{name} ha superado el límite de aviso.",
                            timestamp_s,
                        )
                    )
            elif status == "invalid":
                message = f"{name} tiene una lectura de seguridad inválida."
                alarms.append(
                    Alarm(
                        name=name,
                        severity="invalid",
                        message=message,
                    )
                )
                incidents.extend(
                    active
                    for active in self._active_incidents.values()
                    if active.name == name and active.severity != "invalid"
                )
                incidents.append(
                    self._get_or_create_incident(
                        name,
                        "invalid",
                        message,
                        timestamp_s,
                    )
                )
            else:
                incidents.extend(
                    self._resolve_incidents(name, timestamp_s)
                )

        if assessment.overall_status == "critical":
            self.emergency_system.activate(scram=False)

        self.controller.apply(assessment)

        return SafetyIntegrationState(
            assessment=assessment,
            alarms=tuple(alarms),
            incidents=tuple(incidents),
            emergency_active=self.emergency_system.state().active,
        )

    def _get_or_create_incident(
        self,
        name: str,
        severity: str,
        message: str,
        timestamp_s: float,
    ) -> Incident:
        key = (name, severity)
        incident = self._active_incidents.get(key)
        if incident is None:
            incident = Incident(
                timestamp_s=timestamp_s,
                name=name,
                severity=severity,
                message=message,
                source="SafetySystem",
            )
            self._active_incidents[key] = incident
        return incident

    def _resolve_incidents(
        self,
        name: str,
        timestamp_s: float,
        severities: set[str] | None = None,
    ) -> list[Incident]:
        resolved: list[Incident] = []
        for key, active in list(self._active_incidents.items()):
            if active.name != name:
                continue
            if severities is not None and active.severity not in severities:
                continue
            del self._active_incidents[key]
            resolved.append(
                Incident(
                    timestamp_s=timestamp_s,
                    name=active.name,
                    severity=active.severity,
                    message=active.message,
                    source=active.source,
                    status="resolved",
                )
            )
        return resolved

    def set_reactor_dynamics(
        self,
        reactor_dynamics: ReactorDynamics | None,
    ) -> None:
        """Conecta la dinámica usada por la simulación de planta."""

        with self._lock:
            if reactor_dynamics is self.controller.reactor_dynamics:
                return
            self._ensure_composition_mutable()
            self.controller.set_reactor_dynamics(reactor_dynamics)

    def set_scram_coordinator(
        self,
        scram_coordinator: ScramCoordinator,
    ) -> None:
        """Comparte con la seguridad el coordinador único de planta."""

        with self._lock:
            if (
                self.controller.scram_coordinator is scram_coordinator
                and self.emergency_system.scram_coordinator is scram_coordinator
            ):
                return
            self._ensure_composition_mutable()
            # Lock both consumers before checking or changing either pointer.
            # Emergency activation cannot latch the old coordinator between
            # the validation and the two assignments.
            with self.controller._lock:
                with self.emergency_system._lock:
                    for component_name, component in (
                        ("SafetyController", self.controller),
                        ("EmergencySystem", self.emergency_system),
                    ):
                        if (
                            component.scram_coordinator is not scram_coordinator
                            and component.scram_coordinator.scram_latched
                        ):
                            raise RuntimeError(
                                f"No se puede sustituir el coordinador de "
                                f"{component_name} mientras SCRAM esté activo."
                            )
                    self.controller.set_scram_coordinator(scram_coordinator)
                    self.emergency_system.set_scram_coordinator(
                        scram_coordinator
                    )

    def reset(
        self,
        *,
        reset_scram_coordinator: bool = True,
        reset_action: Callable[[], None] | None = None,
        _composition_owner: object | None = None,
    ) -> None:
        """Restablece estados de seguridad y, si se solicita, el coordinador.

        En una planta compuesta, el reset físico debe pasar por
        ``PlantSimulation.reset()``. En uso independiente, un reset con
        ReactorDynamics requiere una acción física explícita.
        """

        with self._lock:
            self._require_shared_scram_coordinator()
            owner = getattr(self, "_plant_composition_owner", None)
            if owner is not None and _composition_owner is not owner:
                raise RuntimeError(
                    "Use PlantSimulation.reset() para restablecer la "
                    "seguridad de una planta compuesta."
                )
            if reset_scram_coordinator:
                self.controller.reset(
                    reset_action=reset_action,
                    _composition_owner=_composition_owner,
                )
            elif reset_action is not None:
                raise ValueError(
                    "reset_action no se puede usar si "
                    "reset_scram_coordinator es False."
                )
            self.emergency_system.deactivate()
            self._active_incidents.clear()

    def _require_shared_scram_coordinator(self) -> None:
        if (
            self.controller.scram_coordinator
            is not self.emergency_system.scram_coordinator
        ):
            raise RuntimeError(
                "SafetyController y EmergencySystem deben compartir el mismo "
                "ScramCoordinator; use SafetyIntegration.set_scram_coordinator()."
            )
