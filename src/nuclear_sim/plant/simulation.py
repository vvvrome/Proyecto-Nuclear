from dataclasses import dataclass, replace
from contextlib import ExitStack
from threading import RLock

from nuclear_sim.plant.composition import PlantCompositionBound
from nuclear_sim.plant.safety_integration import SafetyIntegration
from nuclear_sim.plant.reactor import Reactor
from nuclear_sim.plant.reactor_dynamics import ReactorDynamics
from nuclear_sim.thermal.energy_balance import EnergyBalanceState
from nuclear_sim.thermal.thermal_model import ThermalModel
from nuclear_sim.thermal.power_cycle import PowerCycle
from nuclear_sim.plant.plant_instrumentation import PlantInstrumentation
from nuclear_sim.plant.plant_controller import PlantController
from nuclear_sim.telemetry.collector import TelemetryCollector


@dataclass(frozen=True)
class PlantState:
    time_s: float
    power_mw: float | None
    temperature_k: float
    reactor_status: str

    electrical_power_mw: float | None
    auxiliary_power_mw: float | None
    net_electrical_power_mw: float | None

    external_reactivity: float = 0.0
    control_reactivity: float = 0.0
    openmc_reactivity: float = 0.0
    temperature_reactivity: float = 0.0
    total_reactivity: float = 0.0

    energy_balance: EnergyBalanceState | None = None

    neutron_population: float = 0.0

    transferred_power_mw: float | None = 0.0
    lost_thermal_power_mw: float | None = 0.0
    useful_thermal_power_mw: float | None = 0.0
    coolant_outlet_temperature_k: float | None = 0.0
    steam_power_mw: float | None = 0.0
    mechanical_power_mw: float | None = 0.0
    turbine_speed_rpm: float | None = 0.0

    rejected_heat_mw: float | None = 0.0
    condensed_heat_mw: float | None = 0.0
    condenser_outlet_temperature_k: float | None = 0.0

    pump_hydraulic_power_mw: float | None = 0.0

    reactor_power_mw: float | None = None
    reactor_dynamics_power_mw: float | None = None
    reactor_scram_confirmed: bool | None = None
    reactor_dynamics_scram_confirmed: bool | None = None
    scram_requested: bool | None = None
    scram_complete: bool | None = None
    scram_partial: bool | None = None
    scram_status: str | None = None
    scram_failure_reason: str | None = None


class PlantSimulation(PlantCompositionBound):
    """Coordina modelos de planta y construye snapshots coherentes.

    Si se inyecta ReactorDynamics, su potencia debe coincidir con Reactor al
    componer la planta. Las diferencias se rechazan para que la construcción
    no elija un modelo ni rearme un SCRAM implícitamente. Si la dinámica ya
    está inyectada en un controlador de planta o de seguridad, se reutiliza
    cuando no se proporciona explícitamente.

    PlantState se inicializa desde ReactorDynamics cuando está presente, pero
    solo después de comprobar que su potencia coincide con Reactor. Las salidas
    del ciclo se calculan sin avanzar tiempo; la telemetría emite una muestra
    en el primer paso y cada vez que se publica SCRAM (incluida una condición
    crítica inicial). Durante un SCRAM no confirmado, ``power_mw`` es None,
    el estado enumera las potencias y confirmaciones individuales, y las
    salidas del ciclo dependientes de una potencia global quedan indefinidas.
    Sin ReactorDynamics, reset restaura la fracción de
    Reactor capturada al construir la simulación y el ThermalModel
    independiente. Las operaciones públicas de esta
    instancia se serializan, pero acceder directamente a los modelos inyectados
    o a TelemetryCollector no queda protegido por este lock y requiere
    coordinación externa. La construcción serializa y valida los componentes
    antes de enlazarlos; SimulationRecorder debe serializarse externamente.
    Use PlantSimulation.scram() para publicar el estado;
    PlantController.scram() solo ordena SCRAM y actualiza su actuador.

    La telemetría física no codifica INVALID: ese estado se consulta mediante
    SafetyIntegrationState, sus alarmas e incidentes. Las mediciones no se
    convierten a cero para hacerlas representables.
    """

    _composition_fields = frozenset(
        {
            "reactor",
            "thermal_model",
            "power_cycle",
            "reactor_dynamics",
            "instrumentation",
            "controller",
            "telemetry_collector",
            "safety_integration",
        }
    )

    def __init__(
        self,
        reactor: Reactor,
        thermal_model: ThermalModel,
        power_cycle: PowerCycle | None = None,
        reactor_dynamics: ReactorDynamics | None = None,
        instrumentation: PlantInstrumentation | None = None,
        controller: PlantController | None = None,
        telemetry_collector: TelemetryCollector | None = None,
        safety_integration: SafetyIntegration | None = None,
    ):
        # Lock the shared component graph while resolving, validating,
        # reconnecting, and binding it. This prevents a setter from changing
        # one reference between validation and composition.
        with ExitStack() as locks:
            if safety_integration is not None:
                locks.enter_context(safety_integration._lock)
            if controller is not None:
                locks.enter_context(controller._lock)

            safety_controller = None
            emergency_system = None
            if safety_integration is not None:
                safety_controller = safety_integration.controller
                emergency_system = safety_integration.emergency_system
                locks.enter_context(safety_controller._lock)
                locks.enter_context(emergency_system._lock)

            components = []
            if controller is not None:
                components.extend(
                    [controller, controller.scram_coordinator]
                )
            if safety_integration is not None:
                components.extend(
                    [
                        safety_integration,
                        safety_controller,
                        safety_controller.scram_coordinator,
                        emergency_system,
                        emergency_system.scram_coordinator,
                    ]
                )

            seen_locks: set[int] = set()
            if safety_integration is not None:
                seen_locks.add(id(safety_integration._lock))
            if controller is not None:
                seen_locks.add(id(controller._lock))
            if safety_controller is not None:
                seen_locks.add(id(safety_controller._lock))
            if emergency_system is not None:
                seen_locks.add(id(emergency_system._lock))
            seen_components: set[int] = set()
            for component in components:
                if id(component) in seen_components:
                    continue
                seen_components.add(id(component))
                component_lock = getattr(component, "_lock", None)
                if (
                    component_lock is not None
                    and id(component_lock) not in seen_locks
                ):
                    locks.enter_context(component_lock)
                    seen_locks.add(id(component_lock))
                owner = getattr(component, "_plant_composition_owner", None)
                if owner is not None and owner is not self:
                    raise RuntimeError(
                        f"{type(component).__name__} ya pertenece a otra "
                        "PlantSimulation."
                    )

            self._initialize(
                reactor=reactor,
                thermal_model=thermal_model,
                power_cycle=power_cycle,
                reactor_dynamics=reactor_dynamics,
                instrumentation=instrumentation,
                controller=controller,
                telemetry_collector=telemetry_collector,
                safety_integration=safety_integration,
            )

    def _initialize(
        self,
        reactor: Reactor,
        thermal_model: ThermalModel,
        power_cycle: PowerCycle | None = None,
        reactor_dynamics: ReactorDynamics | None = None,
        instrumentation: PlantInstrumentation | None = None,
        controller: PlantController | None = None,
        telemetry_collector: TelemetryCollector | None = None,
        safety_integration: SafetyIntegration | None = None,
    ) -> None:
        effective_dynamics = self._resolve_reactor_dynamics(
            reactor_dynamics,
            controller,
            safety_integration,
        )
        self.reactor = reactor
        self.thermal_model = thermal_model
        self.power_cycle = power_cycle
        self.reactor_dynamics = effective_dynamics
        self.instrumentation = instrumentation
        self.controller = controller
        self.telemetry_collector = telemetry_collector
        self.safety_integration = safety_integration
        self._operation_lock = RLock()
        self._initial_power_fraction = (
            reactor.state().power_mw / reactor.rated_power_mw
        )

        if (
            self.reactor_dynamics is not None
            and self.reactor_dynamics.rated_power_mw != reactor.rated_power_mw
        ):
            raise ValueError(
                "ReactorDynamics debe tener la misma potencia nominal "
                "que Reactor."
            )

        if self.controller is not None:
            self._require_same_reactor(
                "PlantController", self.controller.reactor, reactor
            )
            self._require_same_reactor(
                "ScramCoordinator de PlantController",
                self.controller.scram_coordinator.reactor,
                reactor,
            )
        if self.safety_integration is not None:
            self._require_same_reactor(
                "SafetyIntegration", self.safety_integration.reactor, reactor
            )
            self._require_same_reactor(
                "SafetyController",
                self.safety_integration.controller.reactor,
                reactor,
            )
            self._require_same_reactor(
                "EmergencySystem",
                self.safety_integration.emergency_system.reactor,
                reactor,
            )
            self._require_same_reactor(
                "ScramCoordinator de EmergencySystem",
                self.safety_integration.emergency_system.scram_coordinator.reactor,
                reactor,
            )
            self._require_same_reactor(
                "ScramCoordinator de SafetyController",
                self.safety_integration.controller.scram_coordinator.reactor,
                reactor,
            )
        coordinator = (
            self.controller.scram_coordinator
            if self.controller is not None
            else (
                self.safety_integration.controller.scram_coordinator
                if self.safety_integration is not None
                else None
            )
        )
        if self.reactor_dynamics is not None:
            reactor_power_mw = self.reactor.state().power_mw
            dynamics_power_mw = self.reactor_dynamics.state().power_mw
            if (
                coordinator is not None
                and coordinator.scram_latched
                and not coordinator.scram_confirmed
            ):
                raise ValueError(
                    "PlantSimulation no puede componerse con un SCRAM activo "
                    "que todavía no está confirmado en todos los modelos."
                )
            if reactor_power_mw != dynamics_power_mw:
                scram_context = (
                    " durante un SCRAM enclavado"
                    if coordinator is not None and coordinator.scram_latched
                    else ""
                )
                raise ValueError(
                    "Reactor y ReactorDynamics tienen potencias iniciales "
                    f"distintas ({reactor_power_mw} MW y "
                    f"{dynamics_power_mw} MW){scram_context}. "
                    "Sincronice explícitamente los modelos antes de crear "
                    "PlantSimulation."
                )
        self._validate_composition_links(coordinator)
        self._commit_composition_links()
        self._safety_state = None

        if self.reactor_dynamics is None:
            reactor_state = self.reactor.state()
            self._state = PlantState(
                time_s=reactor_state.time_s,
                power_mw=reactor_state.power_mw,
                temperature_k=thermal_model.temperature_k,
                reactor_status=reactor_state.status,
                electrical_power_mw=0.0,
                auxiliary_power_mw=0.0,
                net_electrical_power_mw=0.0,
                energy_balance=None,
            )
        else:
            dynamics_state = self.reactor_dynamics.state()
            self._state = PlantState(
                time_s=dynamics_state.time_s,
                power_mw=dynamics_state.power_mw,
                temperature_k=dynamics_state.temperature_k,
                reactor_status=self._status_from_power(
                    dynamics_state.power_mw
                ),
                electrical_power_mw=0.0,
                auxiliary_power_mw=0.0,
                net_electrical_power_mw=0.0,
                external_reactivity=dynamics_state.external_reactivity,
                control_reactivity=dynamics_state.control_reactivity,
                openmc_reactivity=dynamics_state.openmc_reactivity,
                temperature_reactivity=dynamics_state.temperature_reactivity,
                total_reactivity=dynamics_state.total_reactivity,
                neutron_population=dynamics_state.neutron_population,
            )

        self._state = replace(
            self._state,
            **self._scram_observation_fields(),
        )

        if self.safety_integration is not None:
            safety_values = {
                "Core Temperature": self._state.temperature_k,
            }

            if self.power_cycle is not None:
                safety_values["Primary Pressure"] = (
                    self.power_cycle.coolant.pressure_mpa
                )

            try:
                self._safety_state = self.safety_integration.evaluate(
                    values=safety_values,
                    timestamp_s=self._state.time_s,
                )
            except Exception as safety_error:
                coordinator = self._effective_scram_coordinator()
                if coordinator is not None and coordinator.scram_latched:
                    _, publication_errors = self._publish_after_scram()
                    if publication_errors:
                        raise ExceptionGroup(
                            "SCRAM durante la inicialización y publicación "
                            "del estado fallaron.",
                            [safety_error, *publication_errors],
                        ) from safety_error
                raise
            if self._safety_state.assessment.overall_status == "critical":
                _, publication_errors = self._publish_after_scram()
                self._raise_publication_errors(
                    publication_errors,
                    "SCRAM inicial confirmado, pero falló su publicación.",
                )
            else:
                self._calculate_initial_power_cycle()
        else:
            self._calculate_initial_power_cycle()

        # Ownership is committed only after all initialization, safety
        # evaluation, and initial publication have completed successfully.
        self._bind_composition_graph()

    @staticmethod
    def _resolve_reactor_dynamics(
        explicit_dynamics: ReactorDynamics | None,
        controller: PlantController | None,
        safety_integration: SafetyIntegration | None,
    ) -> ReactorDynamics | None:
        candidates: list[tuple[str, ReactorDynamics | None]] = []
        if controller is not None:
            candidates.extend(
                [
                    ("PlantController", controller.reactor_dynamics),
                    (
                        "ScramCoordinator de PlantController",
                        controller.scram_coordinator.reactor_dynamics,
                    ),
                ]
            )
        if safety_integration is not None:
            safety_controller = safety_integration.controller
            candidates.extend(
                [
                    ("SafetyController", safety_controller.reactor_dynamics),
                    (
                        "ScramCoordinator de SafetyController",
                        safety_controller.scram_coordinator.reactor_dynamics,
                    ),
                    (
                        "ScramCoordinator de EmergencySystem",
                        safety_integration.emergency_system
                        .scram_coordinator.reactor_dynamics,
                    ),
                ]
            )

        if explicit_dynamics is not None:
            candidates.append(("PlantSimulation", explicit_dynamics))

        selected: ReactorDynamics | None = None
        selected_component: str | None = None
        for component_name, candidate in candidates:
            if candidate is None:
                continue
            if selected is None:
                selected = candidate
                selected_component = component_name
            elif candidate is not selected:
                raise ValueError(
                    f"{component_name} y {selected_component} utilizan "
                    "instancias distintas de ReactorDynamics."
                )
        return selected

    def _calculate_initial_power_cycle(self) -> None:
        """Calcula salidas iniciales sin avanzar tiempo ni modelos físicos."""

        if self.power_cycle is None:
            return
        cycle_state = self.power_cycle.run(
            reactor_power_mw=self._state.power_mw,
            primary_temperature_k=self._state.temperature_k,
        )
        self._state = replace(
            self._state,
            electrical_power_mw=cycle_state.electrical_power_mw,
            auxiliary_power_mw=cycle_state.pump_electrical_power_mw,
            net_electrical_power_mw=cycle_state.net_electrical_power_mw,
            energy_balance=cycle_state.energy_balance,
            transferred_power_mw=cycle_state.transferred_power_mw,
            lost_thermal_power_mw=cycle_state.lost_thermal_power_mw,
            useful_thermal_power_mw=cycle_state.useful_thermal_power_mw,
            coolant_outlet_temperature_k=(
                cycle_state.coolant_outlet_temperature_k
            ),
            steam_power_mw=cycle_state.steam_power_mw,
            mechanical_power_mw=cycle_state.mechanical_power_mw,
            turbine_speed_rpm=cycle_state.turbine_speed_rpm,
            rejected_heat_mw=cycle_state.rejected_heat_mw,
            condensed_heat_mw=cycle_state.condensed_heat_mw,
            condenser_outlet_temperature_k=(
                cycle_state.condenser_outlet_temperature_k
            ),
            pump_hydraulic_power_mw=cycle_state.pump_hydraulic_power_mw,
        )

    @staticmethod
    def _require_same_reactor(
        component_name: str,
        component_reactor: Reactor,
        reactor: Reactor,
    ) -> None:
        if component_reactor is not reactor:
            raise ValueError(
                f"{component_name} debe utilizar la misma instancia de "
                "Reactor que PlantSimulation."
            )

    def _bind_composition_graph(self) -> None:
        components = [self]
        if self.controller is not None:
            components.extend(
                [self.controller, self.controller.scram_coordinator]
            )
        if self.safety_integration is not None:
            components.extend(
                [
                    self.safety_integration,
                    self.safety_integration.controller,
                    self.safety_integration.controller.scram_coordinator,
                    self.safety_integration.emergency_system,
                ]
            )

        unique_components = []
        seen: set[int] = set()
        for component in components:
            if id(component) in seen:
                continue
            seen.add(id(component))
            unique_components.append(component)

        original_owners = [
            (component, getattr(component, "_plant_composition_owner", None))
            for component in unique_components
        ]
        try:
            for component in unique_components:
                component._bind_to_plant(self)
        except Exception:
            # A failed bind must not leave a component owned by an instance
            # whose constructor is about to raise.
            for component, owner in original_owners:
                object.__setattr__(
                    component,
                    "_plant_composition_owner",
                    owner,
                )
            raise

    def _validate_composition_links(self, coordinator) -> None:
        """Check every link operation before changing component references."""

        dynamics = self.reactor_dynamics
        if (
            coordinator is not None
            and coordinator.reactor_dynamics is not dynamics
            and coordinator.scram_latched
        ):
            raise RuntimeError(
                "No se puede cambiar ReactorDynamics en el coordinador "
                "objetivo mientras SCRAM esté activo."
            )

        if self.safety_integration is None:
            return

        target = (
            self.controller.scram_coordinator
            if self.controller is not None
            else self.safety_integration.controller.scram_coordinator
        )
        components = (
            ("SafetyController", self.safety_integration.controller),
            ("EmergencySystem", self.safety_integration.emergency_system),
        )
        for component_name, component in components:
            current = component.scram_coordinator
            if current is not target and current.scram_latched:
                raise RuntimeError(
                    f"No se puede sustituir el coordinador de "
                    f"{component_name} mientras SCRAM esté activo."
                )

    def _commit_composition_links(self) -> None:
        """Apply reference changes as one rollback-protected transaction."""

        if self.controller is None and self.safety_integration is None:
            return

        components = []
        coordinators = []
        if self.controller is not None:
            components.append(self.controller)
            coordinators.append(self.controller.scram_coordinator)
        if self.safety_integration is not None:
            safety_controller = self.safety_integration.controller
            emergency_system = self.safety_integration.emergency_system
            components.extend([safety_controller, emergency_system])
            coordinators.extend(
                [
                    safety_controller.scram_coordinator,
                    emergency_system.scram_coordinator,
                ]
            )

        old_component_values = []
        seen_components: set[int] = set()
        for component in components:
            if id(component) in seen_components:
                continue
            seen_components.add(id(component))
            for field in ("reactor_dynamics", "scram_coordinator"):
                if hasattr(component, field):
                    old_component_values.append(
                        (component, field, getattr(component, field))
                    )

        old_coordinator_dynamics = []
        seen_coordinators: set[int] = set()
        for coordinator in coordinators:
            if id(coordinator) in seen_coordinators:
                continue
            seen_coordinators.add(id(coordinator))
            old_coordinator_dynamics.append(
                (coordinator, coordinator.reactor_dynamics)
            )

        try:
            if self.controller is not None:
                self.controller.set_reactor_dynamics(self.reactor_dynamics)
            if self.safety_integration is not None:
                if self.controller is not None:
                    self.safety_integration.set_scram_coordinator(
                        self.controller.scram_coordinator
                    )
                else:
                    self.safety_integration.set_reactor_dynamics(
                        self.reactor_dynamics
                    )
                    self.safety_integration.set_scram_coordinator(
                        self.safety_integration.controller.scram_coordinator
                    )
        except Exception:
            # Setters run under all graph locks acquired by __init__. Restore
            # references directly so even a setter that failed after its
            # first assignment cannot leave a split coordinator graph.
            for component, field, value in old_component_values:
                object.__setattr__(component, field, value)
            for coordinator, dynamics in old_coordinator_dynamics:
                object.__setattr__(coordinator, "_reactor_dynamics", dynamics)
            raise

    def _effective_scram_coordinator(self):
        if self.controller is not None:
            return self.controller.scram_coordinator
        if self.safety_integration is not None:
            return self.safety_integration.controller.scram_coordinator
        return None

    def _scram_observation_fields(self) -> dict[str, object]:
        reactor_power_mw = self.reactor.state().power_mw
        dynamics_power_mw = (
            self.reactor_dynamics.state().power_mw
            if self.reactor_dynamics is not None
            else None
        )
        coordinator = self._effective_scram_coordinator()

        if coordinator is None:
            global_power = (
                dynamics_power_mw
                if dynamics_power_mw is not None
                else reactor_power_mw
            )
            return {
                "power_mw": global_power,
                "reactor_status": self._status_from_power(global_power),
                "reactor_power_mw": reactor_power_mw,
                "reactor_dynamics_power_mw": dynamics_power_mw,
            }

        snapshot = coordinator.snapshot()
        requested = snapshot.scram_requested
        complete = requested and snapshot.scram_confirmed
        partial = snapshot.scram_partial
        if not requested:
            status = "not_requested"
        elif complete:
            status = "complete"
        elif partial:
            status = "partial"
        else:
            status = snapshot.status

        global_power = (
            dynamics_power_mw
            if dynamics_power_mw is not None
            else reactor_power_mw
        )
        reactor_status = self._status_from_power(global_power)
        if requested and not complete:
            # There is no single global power value while any required model
            # has not confirmed the coordinated shutdown.
            global_power = None
            reactor_status = (
                "scram_partial" if partial else "scram_incomplete"
            )

        failure_reason = None
        if snapshot.last_failures:
            failure_reason = "; ".join(
                f"{component}: {error}"
                for component, error in snapshot.last_failures
            )

        return {
            "power_mw": global_power,
            "reactor_status": reactor_status,
            "reactor_power_mw": reactor_power_mw,
            "reactor_dynamics_power_mw": dynamics_power_mw,
            "reactor_scram_confirmed": snapshot.reactor_scram_confirmed,
            "reactor_dynamics_scram_confirmed": (
                snapshot.reactor_dynamics_scram_confirmed
            ),
            "scram_requested": requested,
            "scram_complete": complete,
            "scram_partial": partial,
            "scram_status": status,
            "scram_failure_reason": failure_reason,
        }

    def state(self) -> PlantState:
        with self._operation_lock:
            return self._state

    @property
    def safety_state(self):
        with self._operation_lock:
            return self._safety_state

    def step(
        self,
        dt_s: float,
        heat_removed_mw: float,
        external_reactivity: float | None = None,
    ) -> PlantState:
        with self._operation_lock:
            return self._step(
                dt_s=dt_s,
                heat_removed_mw=heat_removed_mw,
                external_reactivity=external_reactivity,
            )

    def _step(
        self,
        dt_s: float,
        heat_removed_mw: float,
        external_reactivity: float | None = None,
    ) -> PlantState:
        self._retry_incomplete_scram()

        neutron_population = 0.0
        if self.reactor_dynamics is not None:
            if self.controller is not None:
                self.controller.update_control()

            dynamics_state = self.reactor_dynamics.step(
                dt_s=dt_s,
                heat_removed_mw=heat_removed_mw,
                external_reactivity=external_reactivity,
            )
            self.reactor._synchronize_power_fraction(
                dynamics_state.power_fraction
            )

            power_mw = dynamics_state.power_mw
            temperature_k = dynamics_state.temperature_k
            neutron_population = dynamics_state.neutron_population
            external_rho = dynamics_state.external_reactivity
            control_rho = dynamics_state.control_reactivity
            openmc_rho = dynamics_state.openmc_reactivity
            temperature_rho = dynamics_state.temperature_reactivity
            total_rho = dynamics_state.total_reactivity

            time_s = dynamics_state.time_s

        else:
            self.thermal_model.step(
                thermal_power_mw=self.reactor.state().power_mw,
                heat_removed_mw=heat_removed_mw,
                dt_s=dt_s,
            )

            power_mw = self.reactor.state().power_mw
            temperature_k = self.thermal_model.temperature_k

            external_rho = (
                0.0 if external_reactivity is None else external_reactivity
            )
            control_rho = 0.0
            openmc_rho = 0.0
            temperature_rho = 0.0
            total_rho = external_rho

            time_s = self._state.time_s + dt_s

        electrical_power_mw = 0.0
        auxiliary_power_mw = 0.0
        net_electrical_power_mw = 0.0
        energy_balance = None

        transferred_power_mw = 0.0
        lost_thermal_power_mw = 0.0
        useful_thermal_power_mw = 0.0
        coolant_outlet_temperature_k = 0.0
        steam_power_mw = 0.0
        mechanical_power_mw = 0.0
        turbine_speed_rpm = 0.0

        rejected_heat_mw = 0.0
        condensed_heat_mw = 0.0
        condenser_outlet_temperature_k = 0.0

        pump_hydraulic_power_mw = 0.0

        if self.power_cycle is not None:
            cycle_state = self.power_cycle.run(
                reactor_power_mw=power_mw,
                primary_temperature_k=temperature_k,
            )

            electrical_power_mw = cycle_state.electrical_power_mw
            auxiliary_power_mw = cycle_state.pump_electrical_power_mw
            net_electrical_power_mw = cycle_state.net_electrical_power_mw
            energy_balance = cycle_state.energy_balance
            transferred_power_mw = cycle_state.transferred_power_mw
            lost_thermal_power_mw = cycle_state.lost_thermal_power_mw
            useful_thermal_power_mw = cycle_state.useful_thermal_power_mw

            coolant_outlet_temperature_k = (
                cycle_state.coolant_outlet_temperature_k
            )

            steam_power_mw = cycle_state.steam_power_mw
            mechanical_power_mw = cycle_state.mechanical_power_mw
            turbine_speed_rpm = cycle_state.turbine_speed_rpm

            rejected_heat_mw = cycle_state.rejected_heat_mw
            condensed_heat_mw = cycle_state.condensed_heat_mw

            condenser_outlet_temperature_k = (
                cycle_state.condenser_outlet_temperature_k
            )

            pump_hydraulic_power_mw = (
                cycle_state.pump_hydraulic_power_mw
            )

        reactor_status = self._status_from_power(power_mw)

        self._state = PlantState(
            time_s=time_s,
            power_mw=power_mw,
            temperature_k=temperature_k,
            reactor_status=reactor_status,
            electrical_power_mw=electrical_power_mw,
            auxiliary_power_mw=auxiliary_power_mw,
            net_electrical_power_mw=net_electrical_power_mw,
            external_reactivity=external_rho,
            control_reactivity=control_rho,
            openmc_reactivity=openmc_rho,
            temperature_reactivity=temperature_rho,
            total_reactivity=total_rho,
            energy_balance=energy_balance,
            neutron_population=neutron_population,
            transferred_power_mw=transferred_power_mw,
            lost_thermal_power_mw=lost_thermal_power_mw,
            useful_thermal_power_mw=useful_thermal_power_mw,
            coolant_outlet_temperature_k=(
                coolant_outlet_temperature_k
            ),
            steam_power_mw=steam_power_mw,
            mechanical_power_mw=mechanical_power_mw,
            turbine_speed_rpm=turbine_speed_rpm,
            rejected_heat_mw=rejected_heat_mw,
            condensed_heat_mw=condensed_heat_mw,
            condenser_outlet_temperature_k=(
                condenser_outlet_temperature_k
            ),
            pump_hydraulic_power_mw=pump_hydraulic_power_mw,
        )
        self._state = replace(
            self._state,
            **self._scram_observation_fields(),
        )

        if self.safety_integration is not None:
            safety_values = {
                "Core Temperature": self._state.temperature_k,
            }

            if self.power_cycle is not None:
                safety_values["Primary Pressure"] = (
                    self.power_cycle.coolant.pressure_mpa
                )

            try:
                self._safety_state = self.safety_integration.evaluate(
                    values=safety_values,
                    timestamp_s=self._state.time_s,
                )
            except Exception as safety_error:
                coordinator = (
                    self.safety_integration.controller.scram_coordinator
                )
                if coordinator.scram_latched:
                    _, publication_errors = self._publish_after_scram()
                    if publication_errors:
                        raise ExceptionGroup(
                            "SCRAM automático y publicación del estado "
                            "fallaron.",
                            [safety_error, *publication_errors],
                        ) from safety_error
                raise
            if self._safety_state.assessment.overall_status == "critical":
                _, publication_errors = self._publish_after_scram()
                self._raise_publication_errors(
                    publication_errors,
                    "SCRAM automático confirmado, pero falló su publicación.",
                )
                return self._state

        self._publish_state()
        coordinator = self._effective_scram_coordinator()
        if coordinator is not None and coordinator.scram_latched:
            self._reflect_scram_actuator()

        return self._state

    def reset(self) -> PlantState:
        """Restaura la planta a sus condiciones iniciales."""

        with self._operation_lock:
            return self._reset()

    def _reset(self) -> PlantState:

        if self.controller is not None:
            # PlantController restaura ambos modelos y libera el enclavamiento
            # compartido únicamente después de completar los resets.
            try:
                self.controller.reset(
                    timestamp_s=0.0,
                    additional_reset=self._reset_thermal_model,
                    _composition_owner=self,
                )
            except Exception:
                _, publication_errors = self._publish_after_scram(
                    update_actuator=False
                )
                self._raise_publication_errors(
                    publication_errors,
                    "El reset y la publicación de su estado fallaron.",
                )
                raise
            if self.safety_integration is not None:
                self.safety_integration.reset(
                    reset_scram_coordinator=False,
                    _composition_owner=self,
                )
        else:
            def reset_models_and_sync() -> None:
                if self.reactor_dynamics is not None:
                    dynamics_state = self.reactor_dynamics.reset()
                    power_fraction = dynamics_state.power_fraction
                else:
                    power_fraction = self._initial_power_fraction
                self._reset_thermal_model()
                self.reactor.set_power_fraction(power_fraction)

            if self.safety_integration is not None:
                coordinator = (
                    self.safety_integration.controller.scram_coordinator
                )
                try:
                    coordinator.reset(
                        reset_models_and_sync,
                        _composition_owner=self,
                    )
                except Exception:
                    _, publication_errors = self._publish_after_scram(
                        update_actuator=False
                    )
                    self._raise_publication_errors(
                        publication_errors,
                        "El reset y la publicación de su estado fallaron.",
                    )
                    raise
                self.safety_integration.reset(
                    reset_scram_coordinator=False,
                    _composition_owner=self,
                )
            else:
                reset_models_and_sync()

        if self.reactor_dynamics is None:
            self._state = replace(self._state, time_s=0.0)

        if self.telemetry_collector is not None:
            self.telemetry_collector.reset()

        self._safety_state = None

        # Reconstruye el estado de la planta en t = 0.
        # Un paso de duración cero permite recalcular el ciclo
        # de potencia sin avanzar la simulación.
        return self.step(
            dt_s=0.0,
            heat_removed_mw=0.0,
            external_reactivity=0.0,
        )

    def set_reactor_power(self, power_fraction: float):
        """Establece la potencia del reactor mediante el controlador."""

        if self.controller is None:
            raise RuntimeError(
                "PlantSimulation no tiene un controlador configurado."
            )

        with self._operation_lock:
            return self.controller.set_reactor_power(
                power_fraction=power_fraction,
                timestamp_s=self._state.time_s,
            )

    def scram(self):
        """Activa SCRAM y publica el snapshot y telemetría resultantes."""

        if self.controller is None:
            raise RuntimeError(
                "PlantSimulation no tiene un controlador configurado."
            )

        with self._operation_lock:
            try:
                actuator_state = self.controller.scram(
                    timestamp_s=self._state.time_s,
                    defer_actuator=True,
                )
            except Exception as scram_error:
                if self.controller.scram_coordinator.scram_latched:
                    actuator_state, publication_errors = (
                        self._publish_after_scram()
                    )
                    if publication_errors:
                        raise ExceptionGroup(
                            "SCRAM manual y publicación del estado fallaron.",
                            [scram_error, *publication_errors],
                        ) from scram_error
                raise
            actuator_state, publication_errors = self._publish_after_scram()
            self._raise_publication_errors(
                publication_errors,
                "SCRAM manual confirmado, pero falló su publicación.",
            )
            return actuator_state

    def _status_from_power(self, power_mw: float) -> str:
        if power_mw <= 0.0:
            return "shutdown"

        fraction = power_mw / self.reactor.rated_power_mw

        if fraction < 0.05:
            return "startup"

        if fraction < 0.95:
            return "operating"

        return "full_power"

    def _reset_thermal_model(self) -> None:
        if (
            self.reactor_dynamics is None
            or self.thermal_model is not self.reactor_dynamics.thermal_model
        ):
            self.thermal_model.reset()

    def _retry_incomplete_scram(self) -> None:
        coordinator = self._effective_scram_coordinator()
        if (
            coordinator is None
            or not coordinator.scram_latched
            or coordinator.scram_confirmed
        ):
            return

        try:
            coordinator.scram()
        except Exception as scram_error:
            _, publication_errors = self._publish_after_scram()
            if publication_errors:
                raise ExceptionGroup(
                    "Reintento de SCRAM y publicación del estado fallaron.",
                    [scram_error, *publication_errors],
                ) from scram_error
            raise

    def _refresh_state_after_scram(self) -> None:
        """Actualiza el estado observable tras la respuesta automática."""

        dynamics_state = (
            self.reactor_dynamics.state()
            if self.reactor_dynamics is not None
            else None
        )
        scram_fields = self._scram_observation_fields()
        power_mw = scram_fields["power_mw"]
        incomplete = (
            scram_fields["scram_requested"] is True
            and scram_fields["scram_complete"] is False
        )

        changes = dict(scram_fields)
        if dynamics_state is not None:
            changes.update(
                temperature_k=dynamics_state.temperature_k,
                neutron_population=dynamics_state.neutron_population,
                external_reactivity=dynamics_state.external_reactivity,
                control_reactivity=dynamics_state.control_reactivity,
                openmc_reactivity=dynamics_state.openmc_reactivity,
                temperature_reactivity=dynamics_state.temperature_reactivity,
                total_reactivity=dynamics_state.total_reactivity,
            )
        else:
            changes["temperature_k"] = self.thermal_model.temperature_k

        if self.power_cycle is not None:
            unavailable = None if incomplete else 0.0
            changes.update(
                electrical_power_mw=unavailable,
                auxiliary_power_mw=unavailable,
                net_electrical_power_mw=unavailable,
                energy_balance=None,
                transferred_power_mw=unavailable,
                lost_thermal_power_mw=unavailable,
                useful_thermal_power_mw=unavailable,
                coolant_outlet_temperature_k=unavailable,
                steam_power_mw=unavailable,
                mechanical_power_mw=unavailable,
                turbine_speed_rpm=unavailable,
                rejected_heat_mw=unavailable,
                condensed_heat_mw=unavailable,
                condenser_outlet_temperature_k=unavailable,
                pump_hydraulic_power_mw=unavailable,
            )

        # Publish the physical model state before recalculating dependent
        # cycle outputs. If the cycle calculation fails, the snapshot still
        # cannot retain the pre-SCRAM reactor power.
        self._state = replace(self._state, **changes)

        if (
            self.power_cycle is not None
            and not incomplete
            and power_mw is not None
        ):
            cycle_state = self.power_cycle.run(
                reactor_power_mw=power_mw,
                primary_temperature_k=changes.get(
                    "temperature_k", self._state.temperature_k
                ),
            )
            cycle_changes = dict(
                electrical_power_mw=cycle_state.electrical_power_mw,
                auxiliary_power_mw=cycle_state.pump_electrical_power_mw,
                net_electrical_power_mw=cycle_state.net_electrical_power_mw,
                energy_balance=cycle_state.energy_balance,
                transferred_power_mw=cycle_state.transferred_power_mw,
                lost_thermal_power_mw=cycle_state.lost_thermal_power_mw,
                useful_thermal_power_mw=cycle_state.useful_thermal_power_mw,
                coolant_outlet_temperature_k=(
                    cycle_state.coolant_outlet_temperature_k
                ),
                steam_power_mw=cycle_state.steam_power_mw,
                mechanical_power_mw=cycle_state.mechanical_power_mw,
                turbine_speed_rpm=cycle_state.turbine_speed_rpm,
                rejected_heat_mw=cycle_state.rejected_heat_mw,
                condensed_heat_mw=cycle_state.condensed_heat_mw,
                condenser_outlet_temperature_k=(
                    cycle_state.condenser_outlet_temperature_k
                ),
                pump_hydraulic_power_mw=cycle_state.pump_hydraulic_power_mw,
            )
            self._state = replace(self._state, **cycle_changes)


    def _publish_after_scram(
        self,
        *,
        update_actuator: bool = True,
    ) -> tuple[object | None, list[Exception]]:
        errors: list[Exception] = []
        try:
            self._refresh_state_after_scram()
        except Exception as error:
            errors.append(error)

        try:
            self._publish_state()
        except Exception as error:
            errors.append(error)

        actuator_state = None
        if update_actuator:
            try:
                actuator_state = self._reflect_scram_actuator()
            except Exception as error:
                errors.append(error)

        return actuator_state, errors

    @staticmethod
    def _raise_publication_errors(
        errors: list[Exception],
        message: str,
    ) -> None:
        if not errors:
            return
        if len(errors) == 1:
            raise errors[0]
        raise ExceptionGroup(message, errors)

    def _reflect_scram_actuator(self):
        if (
            self.controller is not None
            and self.controller.scram_coordinator.scram_latched
        ):
            return self.controller.reflect_scram_actuator(self._state.time_s)
        return None

    def _publish_state(self) -> None:
        """Publica un único snapshot actualizado a los consumidores."""

        errors: list[Exception] = []
        if self.instrumentation is not None:
            try:
                self.instrumentation.update(self._state)
            except Exception as error:
                errors.append(error)
        if self.telemetry_collector is not None:
            try:
                self.telemetry_collector.collect(self._state)
            except Exception as error:
                errors.append(error)
        self._raise_publication_errors(
            errors,
            "Falló la publicación del estado de planta.",
        )
