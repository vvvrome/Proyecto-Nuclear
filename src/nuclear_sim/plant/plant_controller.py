from threading import RLock
from typing import TYPE_CHECKING, Callable

from nuclear_sim.plant.composition import PlantCompositionBound
from nuclear_sim.plant.reactor import Reactor
from nuclear_sim.plant.scram import ScramCoordinator
from nuclear_sim.instrumentation.actuator import Actuator

if TYPE_CHECKING:
    from nuclear_sim.plant.plant_instrumentation import PlantInstrumentation
    from nuclear_sim.plant.reactor_dynamics import ReactorDynamics


class PlantController(PlantCompositionBound):
    """Controlador de los actuadores principales de la planta."""

    _composition_fields = frozenset(
        {
            "reactor",
            "reactor_dynamics",
            "scram_coordinator",
            "power_control",
            "scram_actuator",
        }
    )

    def __init__(
        self,
        reactor: Reactor,
        instrumentation: "PlantInstrumentation | None" = None,
        reactor_dynamics: "ReactorDynamics | None" = None,
        control_gain: float = 0.002,
        control_reactivity_limit: float = 0.002,
        scram_coordinator: ScramCoordinator | None = None,
    ) -> None:
        self.reactor = reactor
        self.reactor_dynamics = reactor_dynamics
        self.scram_coordinator = (
            scram_coordinator
            if scram_coordinator is not None
            else ScramCoordinator(reactor, reactor_dynamics)
        )
        if self.scram_coordinator.reactor is not reactor:
            raise ValueError(
                "ScramCoordinator debe utilizar la misma instancia de "
                "Reactor que PlantController."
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

        if control_gain <= 0:
            raise ValueError(
                "La ganancia de control debe de ser positiva"
            )

        if control_reactivity_limit <= 0:
            raise ValueError(
                "El limite de reactividad debe de ser positivo"
            )

        self.control_gain = float(control_gain)
        self.control_reactivity_limit = float(
            control_reactivity_limit
        )
        self._lock = RLock()

        if self.reactor_dynamics is not None:
            dynamics_state = self.reactor_dynamics.state()
            self.target_power_fraction = dynamics_state.power_fraction
        else:
            self.target_power_fraction = (
                reactor.state().power_mw
                / reactor.rated_power_mw
            )
        self._initial_power_fraction = self.target_power_fraction

        if instrumentation is not None:
            self.power_control = instrumentation.system.get_actuator(
                "reactor_power_control"
            )
            self.scram_actuator = instrumentation.system.get_actuator(
                "scram"
            )
            self.power_control.set_position(
                position=self.target_power_fraction,
                timestamp_s=0.0,
            )
        else:
            self.power_control = Actuator(
                name="reactor_power_control",
                initial_position=self.target_power_fraction,
            )

            self.scram_actuator = Actuator(
                name="scram",
                initial_position=0.0,
            )

        if self.scram_coordinator.scram_latched:
            self.scram_actuator.set_position(
                position=1.0,
                timestamp_s=0.0,
            )

    def update_control(self) -> float:
        """Actualiza la reactividad de control según el error de potencia."""

        with self._lock:
            if self.reactor_dynamics is None:
                return 0.0

            current_state = self.reactor_dynamics.state()

            current_power_fraction = (
                current_state.power_mw
                / self.reactor.rated_power_mw
            )

            error = (
                self.target_power_fraction
                - current_power_fraction
            )

            control_reactivity = self.control_gain * error

            control_reactivity = max(
                -self.control_reactivity_limit,
                min(
                    control_reactivity,
                    self.control_reactivity_limit,
                ),
            )

            self.reactor_dynamics.set_control_reactivity(
                control_reactivity
            )

            return control_reactivity

    def set_reactor_power(
        self,
        power_fraction: float,
        timestamp_s: float,
    ):
        """Establece la potencia objetivo del reactor."""

        with self._lock:
            if self.scram_coordinator.scram_latched:
                raise RuntimeError(
                    "No se puede cambiar la potencia mientras SCRAM esté "
                    "enclavado; complete primero el reset de la planta."
                )
            state = self.power_control.set_position(
                position=power_fraction,
                timestamp_s=timestamp_s,
            )

            self.target_power_fraction = power_fraction

            if self.reactor_dynamics is None:
                self.reactor.set_power_fraction(power_fraction)
            else:
                self.update_control()

        return state

    def scram(self, timestamp_s: float, *, defer_actuator: bool = False):
        """Emite SCRAM coordinado y actualiza el actuador local.

        Este método no publica ``PlantState`` ni telemetría; las aplicaciones
        deben usar ``PlantSimulation.scram()`` para completar ese ciclo.
        """

        with self._lock:
            self.scram_coordinator.scram()
            if defer_actuator:
                return None
            return self.scram_actuator.set_position(
                position=1.0,
                timestamp_s=timestamp_s,
            )

    def reset(
        self,
        timestamp_s: float = 0.0,
        *,
        additional_reset: Callable[[], None] | None = None,
        _composition_owner: object | None = None,
    ):
        """Restaura los modelos antes de liberar el coordinador.

        ``additional_reset`` permite que PlantSimulation incluya sus modelos
        auxiliares en la misma transacción física.
        """

        with self._lock:
            owner = getattr(self, "_plant_composition_owner", None)
            if owner is not None and _composition_owner is not owner:
                raise RuntimeError(
                    "Use PlantSimulation.reset() para restablecer un "
                    "controlador de planta compuesto."
                )

            def reset_models_and_actuators() -> None:
                if self.reactor_dynamics is not None:
                    dynamics_state = self.reactor_dynamics.reset()
                    target_power_fraction = dynamics_state.power_fraction
                    self.reactor_dynamics.set_control_reactivity(0.0)
                else:
                    target_power_fraction = self._initial_power_fraction

                if additional_reset is not None:
                    additional_reset()

                self.reactor.set_power_fraction(target_power_fraction)
                self.power_control.set_position(
                    position=target_power_fraction,
                    timestamp_s=timestamp_s,
                )
                self.scram_actuator.set_position(
                    position=0.0,
                    timestamp_s=timestamp_s,
                )
                self.target_power_fraction = target_power_fraction

            self.scram_coordinator.reset(
                reset_models_and_actuators,
                _composition_owner=_composition_owner,
            )

        return self.actuator_states()

    def set_reactor_dynamics(
        self,
        reactor_dynamics: "ReactorDynamics | None",
    ) -> None:
        """Conecta la dinámica al controlador y al coordinador de SCRAM."""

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

    def reset_scram(self, timestamp_s: float):
        """Restablece la indicación solo cuando no hay SCRAM enclavado."""

        with self._lock:
            if self.scram_coordinator.scram_latched:
                raise RuntimeError(
                    "No se puede restablecer solo el actuador mientras el "
                    "SCRAM siga enclavado; use PlantSimulation.reset()."
                )
            return self.scram_actuator.set_position(
                position=0.0,
                timestamp_s=timestamp_s,
            )

    def reflect_scram_actuator(self, timestamp_s: float):
        """Refleja en el actuador un SCRAM ordenado por otro controlador."""

        with self._lock:
            if not self.scram_coordinator.scram_latched:
                return self.scram_actuator.state()
            return self.scram_actuator.set_position(
                position=1.0,
                timestamp_s=timestamp_s,
            )

    def actuator_states(self):
        """Devuelve el estado actual de los actuadores."""

        with self._lock:
            return {
                "reactor_power_control": self.power_control.state(),
                "scram": self.scram_actuator.state(),
            }
