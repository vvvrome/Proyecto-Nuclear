from dataclasses import dataclass
from threading import RLock

from nuclear_sim.plant.composition import PlantCompositionBound
from nuclear_sim.plant.reactor import Reactor
from nuclear_sim.plant.scram import ScramCoordinator


@dataclass(frozen=True)
class EmergencyState:
    """Estado del sistema de emergencia."""

    active: bool
    cooling_active: bool
    reactor_scrammed: bool


class EmergencySystem(PlantCompositionBound):
    """Gestiona las respuestas de emergencia de la planta."""

    _composition_fields = frozenset({"reactor", "scram_coordinator"})

    def __init__(
        self,
        reactor: Reactor,
        scram_coordinator: ScramCoordinator | None = None,
    ) -> None:
        self.reactor = reactor
        self.scram_coordinator = (
            scram_coordinator
            if scram_coordinator is not None
            else ScramCoordinator(reactor)
        )
        if self.scram_coordinator.reactor is not reactor:
            raise ValueError(
                "ScramCoordinator debe utilizar la misma instancia de "
                "Reactor que EmergencySystem."
            )
        self._active = False
        self._cooling_active = False
        self._lock = RLock()

    def activate(self, *, scram: bool = True) -> EmergencyState:
        """Activa el sistema de emergencia."""

        with self._lock:
            self._active = True
            self._cooling_active = True
            if scram:
                self.scram_coordinator.scram()

            return self.state()

    def deactivate(self) -> EmergencyState:
        """Desactiva el sistema de emergencia."""

        with self._lock:
            self._active = False
            self._cooling_active = False
            return self.state()

    def set_scram_coordinator(
        self,
        scram_coordinator: "ScramCoordinator",
    ) -> None:
        """Comparte el coordinador de la planta, validando Reactor."""

        with self._lock:
            if scram_coordinator is self.scram_coordinator:
                return
            self._ensure_composition_mutable()
            if scram_coordinator.reactor is not self.reactor:
                raise ValueError(
                    "ScramCoordinator debe utilizar la misma instancia de "
                    "Reactor que EmergencySystem."
                )
            if (
                self.scram_coordinator.scram_latched
                and scram_coordinator is not self.scram_coordinator
            ):
                raise RuntimeError(
                    "No se puede sustituir un coordinador con SCRAM activo."
                )
            self.scram_coordinator = scram_coordinator

    def state(self) -> EmergencyState:
        """Devuelve el estado actual."""

        with self._lock:
            return EmergencyState(
                active=self._active,
                cooling_active=self._cooling_active,
                reactor_scrammed=self.scram_coordinator.scram_confirmed,
            )
