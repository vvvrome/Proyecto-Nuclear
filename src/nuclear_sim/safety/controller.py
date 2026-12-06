from threading import RLock
from typing import Callable

from nuclear_sim.plant.composition import PlantCompositionBound
from nuclear_sim.plant.reactor import Reactor
from nuclear_sim.plant.reactor_dynamics import ReactorDynamics
from nuclear_sim.plant.scram import ScramCoordinator
from nuclear_sim.safety.system import SafetyAssessment


class SafetyController(PlantCompositionBound):
    """Controlador de respuesta ante condiciones de seguridad."""

    _composition_fields = frozenset(
        {"reactor", "reactor_dynamics", "scram_coordinator"}
    )

    def __init__(
        self,
        reactor: Reactor,
        reactor_dynamics: ReactorDynamics | None = None,
        scram_coordinator: ScramCoordinator | None = None,
    ) -> None:
        self.reactor = reactor
        self._lock = RLock()
        self.reactor_dynamics = reactor_dynamics
        self.scram_coordinator = (
            scram_coordinator
            if scram_coordinator is not None
            else ScramCoordinator(reactor, reactor_dynamics)
        )
        if self.scram_coordinator.reactor is not reactor:
            raise ValueError(
                "ScramCoordinator debe utilizar la misma instancia de "
                "Reactor que SafetyController."
            )
        if reactor_dynamics is not None:
            self.scram_coordinator.set_reactor_dynamics(reactor_dynamics)
        else:
            self.reactor_dynamics = self.scram_coordinator.reactor_dynamics

        if (
            self.reactor_dynamics is not None
            and self.reactor_dynamics.rated_power_mw != reactor.rated_power_mw
        ):
            raise ValueError(
                "ReactorDynamics debe tener la misma potencia nominal "
                "que Reactor."
            )

    def apply(self, assessment: SafetyAssessment) -> None:
        """Aplica la respuesta correspondiente al estado de seguridad."""

        with self._lock:
            if assessment.overall_status == "critical":
                self.scram_coordinator.scram()

    def set_reactor_dynamics(
        self,
        reactor_dynamics: ReactorDynamics | None,
    ) -> None:
        """Conecta la dinámica que comparte el SCRAM con el reactor."""

        with self._lock:
            if reactor_dynamics is self.reactor_dynamics:
                return
            self._ensure_composition_mutable()
            if (
                reactor_dynamics is not None
                and reactor_dynamics.rated_power_mw != self.reactor.rated_power_mw
            ):
                raise ValueError(
                    "ReactorDynamics debe tener la misma potencia nominal "
                    "que Reactor."
                )
            self.scram_coordinator.set_reactor_dynamics(reactor_dynamics)
            self.reactor_dynamics = reactor_dynamics

    def set_scram_coordinator(
        self,
        scram_coordinator: ScramCoordinator,
    ) -> None:
        """Comparte el coordinador único de SCRAM de la planta."""

        with self._lock:
            if scram_coordinator is self.scram_coordinator:
                return
            self._ensure_composition_mutable()
            if scram_coordinator.reactor is not self.reactor:
                raise ValueError(
                    "ScramCoordinator debe utilizar la misma instancia de "
                    "Reactor que SafetyController."
                )
            if (
                scram_coordinator.reactor_dynamics is not None
                and scram_coordinator.reactor_dynamics.rated_power_mw
                != self.reactor.rated_power_mw
            ):
                raise ValueError(
                    "ReactorDynamics del coordinador debe tener la misma "
                    "potencia nominal que Reactor."
                )
            if (
                self.scram_coordinator.scram_latched
                and scram_coordinator is not self.scram_coordinator
            ):
                raise RuntimeError(
                    "No se puede sustituir un coordinador con SCRAM activo."
                )
            self.scram_coordinator = scram_coordinator
            self.reactor_dynamics = scram_coordinator.reactor_dynamics

    def reset(
        self,
        *,
        reset_action: Callable[[], None] | None = None,
        _composition_owner: object | None = None,
    ) -> None:
        """Libera el enclavamiento ante un reset explícito de la planta."""

        with self._lock:
            owner = getattr(self, "_plant_composition_owner", None)
            if owner is not None and _composition_owner is not owner:
                raise RuntimeError(
                    "Use PlantSimulation.reset() para restablecer la "
                    "seguridad de una planta compuesta."
                )
            self.scram_coordinator.reset(
                reset_action,
                _composition_owner=_composition_owner,
            )
