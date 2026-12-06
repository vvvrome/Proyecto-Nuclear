from dataclasses import dataclass
from threading import RLock
from typing import TYPE_CHECKING, Callable

from nuclear_sim.plant.composition import PlantCompositionBound
from nuclear_sim.plant.reactor import Reactor

if TYPE_CHECKING:
    from nuclear_sim.plant.reactor_dynamics import ReactorDynamics


@dataclass(frozen=True)
class ScramCoordinatorSnapshot:
    """Lectura atómica de confirmaciones y errores de SCRAM."""

    status: str
    reactor_scram_confirmed: bool
    reactor_dynamics_required: bool
    reactor_dynamics_scram_confirmed: bool | None
    last_failures: tuple[tuple[str, Exception], ...]

    @property
    def scram_requested(self) -> bool:
        return self.status != ScramCoordinator.READY

    @property
    def scram_confirmed(self) -> bool:
        return self.reactor_scram_confirmed and (
            not self.reactor_dynamics_required
            or self.reactor_dynamics_scram_confirmed is True
        )

    @property
    def scram_partial(self) -> bool:
        if not self.scram_requested or self.scram_confirmed:
            return False
        confirmations = [self.reactor_scram_confirmed]
        if self.reactor_dynamics_required:
            confirmations.append(
                self.reactor_dynamics_scram_confirmed is True
            )
        return any(confirmations) and not all(confirmations)


class ScramCoordinatorError(RuntimeError):
    """Indica que no se pudo completar una transición coordinada."""

    def __init__(
        self,
        operation: str,
        failures: tuple[tuple[str, Exception], ...],
    ) -> None:
        self.operation = operation
        self.failures = failures
        details = "; ".join(
            f"{component}: {error}" for component, error in failures
        )
        super().__init__(f"{operation} de SCRAM incompleto ({details}).")


class ScramCoordinator(PlantCompositionBound):
    """Serializa SCRAM y el reset de los modelos que coordina.

    El SCRAM solo queda completado cuando Reactor y la dinámica opcional han
    aceptado la orden. Si un modelo falla, el enclavamiento permanece activo;
    una llamada posterior reintenta únicamente los modelos aún pendientes.
    """

    READY = "ready"
    IN_PROGRESS = "in_progress"
    COMPLETE = "complete"
    FAILED = "failed"
    RESETTING = "resetting"
    RESET_FAILED = "reset_failed"
    _composition_fields = frozenset({"_reactor", "_reactor_dynamics"})

    def __init__(
        self,
        reactor: Reactor,
        reactor_dynamics: "ReactorDynamics | None" = None,
    ) -> None:
        if (
            reactor_dynamics is not None
            and reactor_dynamics.rated_power_mw != reactor.rated_power_mw
        ):
            raise ValueError(
                "ReactorDynamics debe tener la misma potencia nominal "
                "que Reactor."
            )
        self._reactor = reactor
        self._reactor_dynamics = reactor_dynamics
        self._lock = RLock()
        self._status = self.READY
        self._reactor_scrammed = False
        self._dynamics_scrammed = False
        self._last_failures: tuple[tuple[str, Exception], ...] = ()

    @property
    def reactor(self) -> Reactor:
        """Reactor inmutable asociado al coordinador."""

        return self._reactor

    @property
    def reactor_dynamics(self) -> "ReactorDynamics | None":
        """Dinámica coordinada, modificable solo mientras está libre."""

        with self._lock:
            return self._reactor_dynamics

    @property
    def status(self) -> str:
        """Estado actual de la transición SCRAM/reset."""

        with self._lock:
            return self._status

    @property
    def scram_latched(self) -> bool:
        """True desde que comienza SCRAM hasta un reset completado."""

        with self._lock:
            return self._status != self.READY

    @property
    def scram_confirmed(self) -> bool:
        """Indica que todos los modelos configurados aceptaron SCRAM."""

        with self._lock:
            return self._reactor_scrammed and (
                self._reactor_dynamics is None or self._dynamics_scrammed
            )

    @property
    def last_failures(self) -> tuple[tuple[str, Exception], ...]:
        """Errores de la última transición incompleta, si la hubo."""

        with self._lock:
            return self._last_failures

    def snapshot(self) -> ScramCoordinatorSnapshot:
        """Devuelve una vista coherente de las confirmaciones actuales."""

        with self._lock:
            dynamics_required = self._reactor_dynamics is not None
            return ScramCoordinatorSnapshot(
                status=self._status,
                reactor_scram_confirmed=self._reactor_scrammed,
                reactor_dynamics_required=dynamics_required,
                reactor_dynamics_scram_confirmed=(
                    self._dynamics_scrammed if dynamics_required else None
                ),
                last_failures=self._last_failures,
            )

    def set_reactor_dynamics(
        self,
        reactor_dynamics: "ReactorDynamics | None",
    ) -> None:
        """Conecta la dinámica solo mientras el coordinador está libre."""

        with self._lock:
            if reactor_dynamics is self._reactor_dynamics:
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
            if (
                self._status != self.READY
                and reactor_dynamics is not self._reactor_dynamics
            ):
                raise RuntimeError(
                    "No se puede cambiar ReactorDynamics mientras el SCRAM "
                    "está activo o incompleto; complete primero el reset."
                )
            self._reactor_dynamics = reactor_dynamics

    def scram(self) -> bool:
        """Ordena SCRAM una vez; reintenta solo los modelos que fallaron.

        Returns:
            True si esta llamada completó SCRAM; False si ya estaba completo.

        Raises:
            ScramCoordinatorError: si uno o ambos modelos rechazaron la orden.
        """

        with self._lock:
            if self._status == self.COMPLETE:
                return False
            if self._status in {self.IN_PROGRESS, self.RESETTING}:
                raise RuntimeError(
                    f"No se puede iniciar SCRAM durante {self._status}."
                )
            self._status = self.IN_PROGRESS
            failures = self._apply_pending_scram_locked()
            self._last_failures = tuple(failures)
            if failures:
                self._status = self.FAILED
                raise ScramCoordinatorError(
                    "SCRAM", tuple(failures)
                ) from failures[0][1]

            self._status = self.COMPLETE
            return True

    def reset(
        self,
        reset_action: Callable[[], None] | None = None,
        *,
        _composition_owner: object | None = None,
    ) -> None:
        """Libera el enclavamiento tras el reset físico opcional.

        ``reset_action`` se ejecuta bajo el mismo lock que SCRAM. Si falla,
        ambos modelos reciben un intento de SCRAM antes de propagar el error.
        Un reset sin acción no puede liberar una dinámica que haya confirmado
        SCRAM. Una planta compuesta solo puede resetearse desde su propietario.
        """

        with self._lock:
            owner = getattr(self, "_plant_composition_owner", None)
            if owner is not None and _composition_owner is not owner:
                raise RuntimeError(
                    "Use PlantSimulation.reset() para restablecer el "
                    "coordinador de una planta compuesta."
                )
            if self._status in {self.IN_PROGRESS, self.RESETTING}:
                raise RuntimeError(
                    f"No se puede resetear el coordinador durante {self._status}."
                )
            if reset_action is None:
                if self._status in {self.FAILED, self.RESET_FAILED}:
                    raise RuntimeError(
                        "No se puede liberar un SCRAM incompleto sin "
                        "completar un reset físico."
                    )
                if self._reactor_scrammed or self._dynamics_scrammed:
                    raise RuntimeError(
                        "Se requiere un reset físico de Reactor y de "
                        "ReactorDynamics antes de liberar el enclavamiento."
                    )
                self._status = self.READY
                self._reactor_scrammed = False
                self._dynamics_scrammed = False
                self._last_failures = ()
                return

            self._status = self.RESETTING
            self._reactor_scrammed = False
            self._dynamics_scrammed = False
            self._last_failures = ()
            try:
                reset_action()
            except Exception as error:
                failures = [("reset", error)]
                failures.extend(self._apply_pending_scram_locked())
                self._status = self.RESET_FAILED
                self._last_failures = tuple(failures)
                raise ScramCoordinatorError(
                    "Reset", tuple(failures)
                ) from error

            self._status = self.READY
            self._last_failures = ()

    def _apply_pending_scram_locked(self) -> list[tuple[str, Exception]]:
        failures: list[tuple[str, Exception]] = []
        if not self._reactor_scrammed:
            try:
                self.reactor.scram()
                self._reactor_scrammed = True
            except Exception as error:
                failures.append(("Reactor", error))

        if self._reactor_dynamics is not None and not self._dynamics_scrammed:
            try:
                self._reactor_dynamics.scram()
                self._dynamics_scrammed = True
            except Exception as error:
                failures.append(("ReactorDynamics", error))

        return failures
