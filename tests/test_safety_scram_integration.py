from threading import Barrier, Event, Lock, Thread

import pytest

from nuclear_sim.plant.reactor import Reactor
from nuclear_sim.plant.reactor_dynamics import ReactorDynamics
from nuclear_sim.plant.plant_controller import PlantController
from nuclear_sim.plant.plant_instrumentation import PlantInstrumentation
from nuclear_sim.plant.scram import ScramCoordinator, ScramCoordinatorError
from nuclear_sim.plant.safety_integration import SafetyIntegration
from nuclear_sim.plant.simulation import PlantSimulation
from nuclear_sim.safety.limits import SafetyLimit
from nuclear_sim.safety.controller import SafetyController
from nuclear_sim.safety.emergency import EmergencySystem
from nuclear_sim.safety.system import SafetySystem
from nuclear_sim.telemetry.collector import TelemetryCollector
from nuclear_sim.thermal.coolant import Coolant
from nuclear_sim.thermal.generator import Generator
from nuclear_sim.thermal.heat_transfer import HeatTransferModel
from nuclear_sim.thermal.power_cycle import PowerCycle
from nuclear_sim.thermal.steam_generator import SteamGenerator
from nuclear_sim.thermal.thermal_model import ThermalModel
from nuclear_sim.thermal.turbine import Turbine


def build_safety_system(
    warning: float = 800.0,
    critical: float = 801.0,
) -> SafetySystem:
    safety = SafetySystem()
    safety.add_limit(
        SafetyLimit(
            name="Core Temperature",
            warning=warning,
            critical=critical,
        )
    )
    return safety


def build_dynamic_plant(initial_temperature_k: float = 799.0):
    reactor = Reactor(rated_power_mw=100.0)
    reactor.set_power_fraction(1.0)
    thermal = ThermalModel(
        initial_temperature_k=initial_temperature_k,
        thermal_capacity_mj_per_k=1.0,
    )
    dynamics = ReactorDynamics(
        rated_power_mw=100.0,
        thermal_model=thermal,
    )
    safety = SafetyIntegration(
        reactor=reactor,
        safety_system=build_safety_system(),
        reactor_dynamics=dynamics,
    )
    return reactor, dynamics, thermal, safety


def build_power_cycle(pressure_mpa: float = 15.5) -> PowerCycle:
    return PowerCycle(
        coolant=Coolant(
            mass_flow_kg_s=1000.0,
            inlet_temperature_k=573.15,
            pressure_mpa=pressure_mpa,
        ),
        heat_transfer=HeatTransferModel(),
        steam_generator=SteamGenerator(),
        turbine=Turbine(),
        generator=Generator(),
    )


def count_scram_calls(monkeypatch, reactor, dynamics):
    calls = {"reactor": 0, "dynamics": 0}
    reactor_scram = reactor.scram
    dynamics_scram = dynamics.scram

    def count_reactor_scram():
        calls["reactor"] += 1
        reactor_scram()

    def count_dynamics_scram():
        calls["dynamics"] += 1
        dynamics_scram()

    monkeypatch.setattr(reactor, "scram", count_reactor_scram)
    monkeypatch.setattr(dynamics, "scram", count_dynamics_scram)
    return calls


def test_critical_safety_condition_scrams_reactor_and_dynamics():
    reactor, dynamics, _, safety = build_dynamic_plant()

    result = safety.evaluate({"Core Temperature": 802.0})

    assert result.assessment.overall_status == "critical"
    assert reactor.state().power_mw == pytest.approx(0.0)
    assert dynamics.state().power_mw == pytest.approx(0.0)
    assert dynamics.state().neutron_population == pytest.approx(0.0)


def test_scrammed_dynamics_does_not_recover_on_next_step():
    _, dynamics, _, safety = build_dynamic_plant()
    safety.evaluate({"Core Temperature": 802.0})

    state = dynamics.step(dt_s=0.1, heat_removed_mw=0.0)

    assert state.power_mw == pytest.approx(0.0)
    assert state.neutron_population == pytest.approx(0.0)


def test_repeated_critical_evaluations_issue_one_coordinated_scram(
    monkeypatch,
):
    reactor, dynamics, _, safety = build_dynamic_plant()
    reactor_scram = reactor.scram
    dynamics_scram = dynamics.scram
    reactor_calls = 0
    dynamics_calls = 0

    def count_reactor_scram():
        nonlocal reactor_calls
        reactor_calls += 1
        reactor_scram()

    def count_dynamics_scram():
        nonlocal dynamics_calls
        dynamics_calls += 1
        dynamics_scram()

    monkeypatch.setattr(reactor, "scram", count_reactor_scram)
    monkeypatch.setattr(dynamics, "scram", count_dynamics_scram)

    safety.evaluate({"Core Temperature": 802.0})
    safety.evaluate({"Core Temperature": 803.0})

    assert reactor_calls == 1
    assert dynamics_calls == 1


def test_scram_latch_survives_normal_state_and_emergency_deactivation(
    monkeypatch,
):
    reactor, dynamics, _, safety = build_dynamic_plant()
    reactor_scram = reactor.scram
    reactor_calls = 0

    def count_reactor_scram():
        nonlocal reactor_calls
        reactor_calls += 1
        reactor_scram()

    monkeypatch.setattr(reactor, "scram", count_reactor_scram)

    safety.evaluate({"Core Temperature": 802.0})
    safety.emergency_system.deactivate()
    safety.evaluate({"Core Temperature": 799.0})
    safety.evaluate({"Core Temperature": 802.0})

    assert reactor_calls == 1
    assert reactor.state().power_mw == pytest.approx(0.0)
    assert dynamics.state().power_mw == pytest.approx(0.0)


@pytest.mark.parametrize("temperature", [799.0, 800.0])
def test_normal_and_warning_conditions_do_not_scram(temperature):
    reactor, dynamics, _, safety = build_dynamic_plant()

    result = safety.evaluate({"Core Temperature": temperature})

    assert result.assessment.overall_status in {"normal", "warning"}
    assert reactor.state().power_mw == pytest.approx(100.0)
    assert dynamics.state().power_mw == pytest.approx(100.0)
    assert dynamics.state().neutron_population > 0.0


def test_deactivating_emergency_does_not_rearm_reactor():
    reactor, dynamics, _, safety = build_dynamic_plant()
    safety.evaluate({"Core Temperature": 802.0})

    state = safety.emergency_system.deactivate()

    assert state.active is False
    assert state.reactor_scrammed is True
    assert reactor.state().power_mw == pytest.approx(0.0)
    assert dynamics.state().power_mw == pytest.approx(0.0)


def test_power_command_cannot_rearm_controller_while_scram_is_latched():
    reactor = Reactor(rated_power_mw=100.0)
    reactor.set_power_fraction(1.0)
    controller = PlantController(reactor)
    controller.scram(timestamp_s=1.0)

    with pytest.raises(RuntimeError, match="SCRAM.*enclavado"):
        controller.set_reactor_power(1.0, timestamp_s=2.0)

    assert reactor.state().power_mw == pytest.approx(0.0)
    controller.reset()
    controller.set_reactor_power(0.4, timestamp_s=3.0)
    assert reactor.state().power_mw == pytest.approx(40.0)


def test_zero_power_alone_is_not_reported_as_confirmed_scram():
    reactor = Reactor(rated_power_mw=100.0)
    emergency = EmergencySystem(reactor)

    assert reactor.state().power_mw == pytest.approx(0.0)
    assert emergency.state().reactor_scrammed is False


def test_plant_state_and_telemetry_capture_post_scram_state():
    reactor, dynamics, thermal, safety = build_dynamic_plant()
    telemetry = TelemetryCollector()
    simulation = PlantSimulation(
        reactor=reactor,
        thermal_model=thermal,
        reactor_dynamics=dynamics,
        safety_integration=safety,
        telemetry_collector=telemetry,
    )
    state = simulation.step(dt_s=0.1, heat_removed_mw=0.0)

    assert state.power_mw == pytest.approx(0.0)
    assert state.reactor_status == "shutdown"
    assert state.neutron_population == pytest.approx(0.0)
    readings = {
        reading.variable: reading.value
        for reading in telemetry.readings
    }
    assert readings["reactor_power"] == pytest.approx(0.0)
    assert readings["neutron_population"] == pytest.approx(0.0)


def test_manual_plant_simulation_scram_updates_state_and_telemetry():
    reactor, dynamics, thermal, _ = build_dynamic_plant()
    controller = PlantController(reactor, reactor_dynamics=dynamics)
    telemetry = TelemetryCollector()
    simulation = PlantSimulation(
        reactor=reactor,
        thermal_model=thermal,
        reactor_dynamics=dynamics,
        controller=controller,
        telemetry_collector=telemetry,
    )
    simulation.step(dt_s=0.1, heat_removed_mw=0.0)

    simulation.scram()

    assert simulation.state().power_mw == pytest.approx(0.0)
    assert simulation.state().neutron_population == pytest.approx(0.0)
    readings = {reading.variable: reading.value for reading in telemetry.readings}
    assert readings["reactor_power"] == pytest.approx(0.0)
    assert readings["neutron_population"] == pytest.approx(0.0)


def test_automatic_scram_updates_plant_controller_actuator():
    reactor, dynamics, thermal, safety = build_dynamic_plant()
    controller = PlantController(reactor, reactor_dynamics=dynamics)
    simulation = PlantSimulation(
        reactor=reactor,
        thermal_model=thermal,
        reactor_dynamics=dynamics,
        controller=controller,
        safety_integration=safety,
    )
    thermal.temperature_k = 802.0

    state = simulation.step(dt_s=0.1, heat_removed_mw=0.0)

    assert state.power_mw == pytest.approx(0.0)
    assert controller.scram_actuator.state().position == pytest.approx(1.0)
    assert controller.scram_coordinator.scram_confirmed is True


def test_plant_reset_releases_scram_latch_and_can_trip_again(monkeypatch):
    reactor, dynamics, thermal, safety = build_dynamic_plant()
    controller = PlantController(reactor, reactor_dynamics=dynamics)
    simulation = PlantSimulation(
        reactor=reactor,
        thermal_model=thermal,
        reactor_dynamics=dynamics,
        controller=controller,
        safety_integration=safety,
    )
    calls = count_scram_calls(monkeypatch, reactor, dynamics)
    thermal.temperature_k = 802.0
    simulation.step(dt_s=0.1, heat_removed_mw=0.0)

    assert reactor.state().power_mw == pytest.approx(0.0)
    assert dynamics.state().neutron_population == pytest.approx(0.0)
    assert safety.emergency_system.state().active is True

    reset_state = simulation.reset()

    assert controller.scram_coordinator.scram_latched is False
    assert safety.emergency_system.state().active is False
    assert reset_state.power_mw == pytest.approx(100.0)
    assert dynamics.state().neutron_population > 0.0

    thermal.temperature_k = 802.0
    tripped_state = simulation.step(dt_s=0.1, heat_removed_mw=0.0)

    assert tripped_state.power_mw == pytest.approx(0.0)
    assert tripped_state.neutron_population == pytest.approx(0.0)
    assert safety.emergency_system.state().active is True
    assert calls == {"reactor": 2, "dynamics": 2}


def test_reset_with_persistent_critical_condition_does_not_restart():
    reactor, dynamics, thermal, safety = build_dynamic_plant()
    safety.safety_system.add_limit(
        SafetyLimit(
            name="Primary Pressure",
            warning=15.0,
            critical=16.0,
        )
    )
    power_cycle = build_power_cycle()
    controller = PlantController(reactor, reactor_dynamics=dynamics)
    simulation = PlantSimulation(
        reactor=reactor,
        thermal_model=thermal,
        power_cycle=power_cycle,
        reactor_dynamics=dynamics,
        controller=controller,
        safety_integration=safety,
    )
    power_cycle.coolant.pressure_mpa = 16.5
    simulation.step(dt_s=0.1, heat_removed_mw=0.0)

    assert safety.emergency_system.state().active is True
    reset_state = simulation.reset()

    assert safety.emergency_system.state().active is True
    assert reset_state.power_mw == pytest.approx(0.0)
    assert reset_state.reactor_status == "shutdown"
    assert dynamics.state().power_mw == pytest.approx(0.0)
    assert dynamics.state().neutron_population == pytest.approx(0.0)


def test_reset_with_controller_releases_latch_after_both_models(monkeypatch):
    reactor, dynamics, thermal, safety = build_dynamic_plant()
    controller = PlantController(reactor, reactor_dynamics=dynamics)
    simulation = PlantSimulation(
        reactor=reactor,
        thermal_model=thermal,
        reactor_dynamics=dynamics,
        controller=controller,
        safety_integration=safety,
    )
    controller.scram(timestamp_s=0.0)
    assert controller.scram_coordinator.scram_latched is True
    events = []
    set_power = reactor.set_power_fraction
    dynamics_reset = dynamics.reset
    coordinator_reset = controller.scram_coordinator.reset

    def track_power(fraction):
        events.append("reactor")
        set_power(fraction)

    def track_dynamics_reset():
        events.append("dynamics")
        return dynamics_reset()

    def track_coordinator_reset(reset_action=None, *, _composition_owner=None):
        events.append("coordinator_begin")

        def verify_reset_action():
            reset_action()
            events.append("models_reset")
            assert controller.scram_coordinator.status == ScramCoordinator.RESETTING

        coordinator_reset(
            verify_reset_action,
            _composition_owner=_composition_owner,
        )
        events.append("coordinator_released")

    monkeypatch.setattr(reactor, "set_power_fraction", track_power)
    monkeypatch.setattr(dynamics, "reset", track_dynamics_reset)
    monkeypatch.setattr(
        controller.scram_coordinator, "reset", track_coordinator_reset
    )

    simulation.reset()

    assert events.count("dynamics") == 1
    assert events.count("coordinator_begin") == 1
    assert events.count("coordinator_released") == 1
    assert events.index("dynamics") < events.index("models_reset")
    assert events.index("reactor") < events.index("models_reset")
    assert events.index("models_reset") < events.index("coordinator_released")
    assert controller.scram_coordinator.scram_latched is False


def test_reset_without_controller_restores_matching_reactor_power():
    reactor, dynamics, thermal, safety = build_dynamic_plant()
    simulation = PlantSimulation(
        reactor=reactor,
        thermal_model=thermal,
        reactor_dynamics=dynamics,
        safety_integration=safety,
    )
    safety.evaluate({"Core Temperature": 802.0})

    state = simulation.reset()

    assert reactor.state().power_mw == pytest.approx(dynamics.state().power_mw)
    assert state.power_mw == pytest.approx(dynamics.state().power_mw)
    assert dynamics.state().power_mw == pytest.approx(100.0)
    assert safety.controller.scram_coordinator.scram_latched is False


@pytest.mark.parametrize("with_controller", [False, True])
def test_reset_with_persistent_critical_condition_rescrams_and_records_zero(
    with_controller,
):
    reactor, dynamics, thermal, safety = build_dynamic_plant()
    safety.safety_system.add_limit(
        SafetyLimit(name="Primary Pressure", warning=15.0, critical=16.0)
    )
    power_cycle = build_power_cycle(pressure_mpa=16.5)
    controller = (
        PlantController(reactor, reactor_dynamics=dynamics)
        if with_controller
        else None
    )
    telemetry = TelemetryCollector()
    simulation = PlantSimulation(
        reactor=reactor,
        thermal_model=thermal,
        power_cycle=power_cycle,
        reactor_dynamics=dynamics,
        controller=controller,
        safety_integration=safety,
        telemetry_collector=telemetry,
    )
    # La presión crítica permanece a través del reset del modelo dinámico.
    simulation.step(dt_s=0.1, heat_removed_mw=0.0)

    state = simulation.reset()

    assert safety.emergency_system.state().active is True
    assert state.power_mw == pytest.approx(0.0)
    assert state.neutron_population == pytest.approx(0.0)
    assert reactor.state().power_mw == pytest.approx(0.0)
    assert dynamics.state().power_mw == pytest.approx(0.0)
    readings = {reading.variable: reading.value for reading in telemetry.readings}
    assert readings["reactor_power"] == pytest.approx(0.0)
    assert readings["neutron_population"] == pytest.approx(0.0)


def test_plant_simulation_rejects_different_plant_controller_reactor():
    reactor, dynamics, thermal, _ = build_dynamic_plant()
    other_reactor = Reactor(rated_power_mw=100.0)
    controller = PlantController(other_reactor, reactor_dynamics=dynamics)

    with pytest.raises(ValueError, match="PlantController.*misma instancia"):
        PlantSimulation(
            reactor=reactor,
            thermal_model=thermal,
            reactor_dynamics=dynamics,
            controller=controller,
        )


def test_plant_controller_rejects_coordinator_bound_to_other_reactor():
    reactor = Reactor(rated_power_mw=100.0)
    other_reactor = Reactor(rated_power_mw=100.0)

    with pytest.raises(ValueError, match="PlantController"):
        PlantController(
            reactor,
            scram_coordinator=ScramCoordinator(other_reactor),
        )


def test_safety_controller_rejects_coordinator_bound_to_other_reactor():
    reactor = Reactor(rated_power_mw=100.0)
    other_reactor = Reactor(rated_power_mw=100.0)

    with pytest.raises(ValueError, match="SafetyController"):
        SafetyController(
            reactor,
            scram_coordinator=ScramCoordinator(other_reactor),
        )


def test_safety_controller_rejects_rebinding_to_other_reactor():
    reactor = Reactor(rated_power_mw=100.0)
    other_reactor = Reactor(rated_power_mw=100.0)
    controller = SafetyController(reactor)

    with pytest.raises(ValueError, match="SafetyController"):
        controller.set_scram_coordinator(ScramCoordinator(other_reactor))


def test_scram_coordinator_reactor_identity_cannot_be_reassigned():
    reactor = Reactor(rated_power_mw=100.0)
    other_reactor = Reactor(rated_power_mw=100.0)
    coordinator = ScramCoordinator(reactor)

    with pytest.raises(AttributeError):
        coordinator.reactor = other_reactor

    assert coordinator.reactor is reactor


def test_plant_controller_uses_dynamics_from_injected_coordinator():
    reactor = Reactor(rated_power_mw=100.0)
    dynamics = ReactorDynamics(
        rated_power_mw=100.0,
        initial_power_fraction=0.4,
    )
    coordinator = ScramCoordinator(reactor, dynamics)

    controller = PlantController(reactor, scram_coordinator=coordinator)

    assert controller.reactor_dynamics is dynamics
    assert controller.target_power_fraction == pytest.approx(0.4)
    assert controller.power_control.state().position == pytest.approx(0.4)


@pytest.mark.parametrize("initial_fraction", [1.0, 0.4, 0.0])
def test_initial_snapshot_uses_explicitly_coherent_model_configuration(
    initial_fraction,
):
    reactor = Reactor(rated_power_mw=100.0)
    reactor.set_power_fraction(initial_fraction)
    thermal = ThermalModel(initial_temperature_k=700.0)
    dynamics = ReactorDynamics(
        rated_power_mw=100.0,
        initial_power_fraction=initial_fraction,
        thermal_model=thermal,
    )
    controller = PlantController(reactor, reactor_dynamics=dynamics)
    safety = SafetyIntegration(
        reactor=reactor,
        safety_system=build_safety_system(),
        reactor_dynamics=dynamics,
    )
    telemetry = TelemetryCollector()
    simulation = PlantSimulation(
        reactor=reactor,
        thermal_model=thermal,
        power_cycle=build_power_cycle(),
        controller=controller,
        safety_integration=safety,
        telemetry_collector=telemetry,
    )

    state = simulation.state()
    expected_power = 100.0 * initial_fraction

    assert simulation.reactor_dynamics is dynamics
    assert reactor.state().power_mw == pytest.approx(expected_power)
    assert dynamics.state().power_mw == pytest.approx(expected_power)
    assert state.power_mw == pytest.approx(expected_power)
    assert state.temperature_k == pytest.approx(dynamics.state().temperature_k)
    assert state.neutron_population == pytest.approx(initial_fraction)
    assert (state.transferred_power_mw > 0.0) is (initial_fraction > 0.0)
    assert state.net_electrical_power_mw <= state.electrical_power_mw
    assert controller.target_power_fraction == pytest.approx(initial_fraction)
    assert controller.power_control.state().position == pytest.approx(
        initial_fraction
    )
    assert controller.scram_coordinator.scram_latched is False
    assert safety.emergency_system.state().reactor_scrammed is False
    assert telemetry.readings == []


@pytest.mark.parametrize(
    ("reactor_fraction", "dynamics_fraction"),
    [(0.0, 1.0), (1.0, 0.4)],
)
def test_initial_power_mismatch_is_rejected_without_mutating_models(
    reactor_fraction,
    dynamics_fraction,
):
    reactor = Reactor(rated_power_mw=100.0)
    reactor.set_power_fraction(reactor_fraction)
    thermal = ThermalModel()
    dynamics = ReactorDynamics(
        rated_power_mw=100.0,
        initial_power_fraction=dynamics_fraction,
        thermal_model=thermal,
    )
    controller = PlantController(reactor, reactor_dynamics=dynamics)
    reactor_power_before = reactor.state().power_mw
    dynamics_power_before = dynamics.state().power_mw

    with pytest.raises(ValueError, match="potencias iniciales distintas"):
        PlantSimulation(
            reactor=reactor,
            thermal_model=thermal,
            reactor_dynamics=dynamics,
            controller=controller,
        )

    assert reactor.state().power_mw == pytest.approx(reactor_power_before)
    assert dynamics.state().power_mw == pytest.approx(dynamics_power_before)
    assert controller.scram_coordinator.scram_latched is False


def test_initial_critical_condition_publishes_zero_power_snapshot():
    reactor = Reactor(rated_power_mw=100.0)
    reactor.set_power_fraction(0.4)
    thermal = ThermalModel(initial_temperature_k=802.0)
    dynamics = ReactorDynamics(
        rated_power_mw=100.0,
        initial_power_fraction=0.4,
        thermal_model=thermal,
    )
    controller = PlantController(reactor, reactor_dynamics=dynamics)
    safety = SafetyIntegration(
        reactor=reactor,
        safety_system=build_safety_system(),
        reactor_dynamics=dynamics,
    )
    telemetry = TelemetryCollector()
    simulation = PlantSimulation(
        reactor=reactor,
        thermal_model=thermal,
        power_cycle=build_power_cycle(),
        controller=controller,
        safety_integration=safety,
        telemetry_collector=telemetry,
    )

    assert simulation.state().power_mw == pytest.approx(0.0)
    assert simulation.state().neutron_population == pytest.approx(0.0)
    assert simulation.state().electrical_power_mw == pytest.approx(0.0)
    assert simulation.state().transferred_power_mw == pytest.approx(0.0)
    assert controller.scram_actuator.state().position == pytest.approx(1.0)
    assert controller.scram_coordinator.scram_confirmed is True
    assert safety.emergency_system.state().active is True
    power_readings = [
        reading.value
        for reading in telemetry.readings
        if reading.variable == "reactor_power"
    ]
    assert power_readings == [pytest.approx(0.0)]


def test_prior_confirmed_scram_stays_latched_when_simulation_is_built():
    reactor = Reactor(rated_power_mw=100.0)
    reactor.set_power_fraction(0.4)
    dynamics = ReactorDynamics(
        rated_power_mw=100.0,
        initial_power_fraction=0.4,
    )
    coordinator = ScramCoordinator(reactor, dynamics)
    coordinator.scram()
    controller = PlantController(
        reactor,
        scram_coordinator=coordinator,
    )

    simulation = PlantSimulation(
        reactor=reactor,
        thermal_model=dynamics.thermal_model,
        controller=controller,
    )

    assert simulation.reactor_dynamics is dynamics
    assert simulation.state().power_mw == pytest.approx(0.0)
    assert reactor.state().power_mw == pytest.approx(0.0)
    assert dynamics.state().power_mw == pytest.approx(0.0)
    assert coordinator.scram_confirmed is True
    assert coordinator.scram_latched is True
    assert controller.scram_actuator.state().position == pytest.approx(1.0)


def test_mismatched_power_while_scram_latched_is_rejected_without_rearming():
    reactor = Reactor(rated_power_mw=100.0)
    reactor.set_power_fraction(0.4)
    dynamics = ReactorDynamics(
        rated_power_mw=100.0,
        initial_power_fraction=0.4,
    )
    coordinator = ScramCoordinator(reactor, dynamics)
    coordinator.scram()
    reactor.set_power_fraction(0.4)

    with pytest.raises(ValueError, match="SCRAM enclavado"):
        PlantSimulation(
            reactor=reactor,
            thermal_model=dynamics.thermal_model,
            reactor_dynamics=dynamics,
            controller=PlantController(
                reactor,
                scram_coordinator=coordinator,
            ),
        )

    assert reactor.state().power_mw == pytest.approx(40.0)
    assert dynamics.state().power_mw == pytest.approx(0.0)
    assert coordinator.scram_latched is True


def test_plant_simulation_without_dynamics_uses_reactor_snapshot():
    reactor = Reactor(rated_power_mw=100.0)
    reactor.set_power_fraction(0.4)
    thermal = ThermalModel(initial_temperature_k=650.0)

    simulation = PlantSimulation(
        reactor=reactor,
        thermal_model=thermal,
    )

    assert simulation.reactor_dynamics is None
    assert simulation.state().power_mw == pytest.approx(40.0)
    assert simulation.state().temperature_k == pytest.approx(650.0)
    assert simulation.state().reactor_status == "operating"


def test_safety_controller_keeps_existing_dynamics_if_rebinding_fails():
    reactor = Reactor(rated_power_mw=100.0)
    dynamics = ReactorDynamics(rated_power_mw=100.0)
    other_dynamics = ReactorDynamics(rated_power_mw=100.0)
    controller = SafetyController(reactor, dynamics)
    controller.scram_coordinator.scram()

    with pytest.raises(RuntimeError, match="SCRAM.*activo"):
        controller.set_reactor_dynamics(other_dynamics)

    assert controller.reactor_dynamics is dynamics
    assert controller.scram_coordinator.reactor_dynamics is dynamics


def test_scram_coordinator_rejects_dynamics_with_different_rated_power():
    reactor = Reactor(rated_power_mw=100.0)
    dynamics = ReactorDynamics(rated_power_mw=200.0)

    with pytest.raises(ValueError, match="misma potencia nominal"):
        ScramCoordinator(reactor, dynamics)


def test_safety_controller_cannot_replace_latched_coordinator():
    reactor = Reactor(rated_power_mw=100.0)
    controller = SafetyController(reactor)
    controller.scram_coordinator.scram()

    with pytest.raises(RuntimeError, match="SCRAM activo"):
        controller.set_scram_coordinator(ScramCoordinator(reactor))


def test_emergency_system_uses_shared_coordinator_when_composed(monkeypatch):
    reactor, dynamics, _, safety = build_dynamic_plant()
    calls = count_scram_calls(monkeypatch, reactor, dynamics)

    state = safety.emergency_system.activate()

    assert state.active is True
    assert state.reactor_scrammed is True
    assert dynamics.state().neutron_population == pytest.approx(0.0)
    assert calls == {"reactor": 1, "dynamics": 1}


def test_emergency_system_rejects_coordinator_bound_to_other_reactor():
    reactor = Reactor(rated_power_mw=100.0)
    other_reactor = Reactor(rated_power_mw=100.0)

    with pytest.raises(ValueError, match="EmergencySystem"):
        EmergencySystem(
            reactor,
            ScramCoordinator(other_reactor),
        )


@pytest.mark.parametrize(
    "mismatch",
    ["integration", "controller", "coordinator", "emergency_coordinator"],
)
def test_plant_simulation_rejects_different_safety_reactor(mismatch):
    reactor, dynamics, thermal, safety = build_dynamic_plant()
    other_reactor = Reactor(rated_power_mw=100.0)
    if mismatch == "integration":
        safety.reactor = other_reactor
    elif mismatch == "controller":
        safety.controller.reactor = other_reactor
    elif mismatch == "emergency_coordinator":
        safety.emergency_system.scram_coordinator = ScramCoordinator(
            other_reactor
        )
    else:
        safety.controller.scram_coordinator = ScramCoordinator(other_reactor)

    with pytest.raises(ValueError, match="misma instancia"):
        PlantSimulation(
            reactor=reactor,
            thermal_model=thermal,
            reactor_dynamics=dynamics,
            safety_integration=safety,
        )


def test_plant_simulation_reunifies_emergency_scram_coordinator():
    reactor, dynamics, thermal, safety = build_dynamic_plant()
    safety.emergency_system.scram_coordinator = ScramCoordinator(
        reactor,
        dynamics,
    )

    PlantSimulation(
        reactor=reactor,
        thermal_model=thermal,
        reactor_dynamics=dynamics,
        safety_integration=safety,
    )

    assert (
        safety.emergency_system.scram_coordinator
        is safety.controller.scram_coordinator
    )


def test_plant_simulation_does_not_partially_rebind_latched_emergency():
    reactor, dynamics, thermal, safety = build_dynamic_plant()
    safety_controller_coordinator = safety.controller.scram_coordinator
    emergency_coordinator = ScramCoordinator(reactor, dynamics)
    emergency_coordinator.scram()
    safety.emergency_system.scram_coordinator = emergency_coordinator
    controller = PlantController(reactor, reactor_dynamics=dynamics)

    with pytest.raises(RuntimeError, match="EmergencySystem"):
        PlantSimulation(
            reactor=reactor,
            thermal_model=thermal,
            reactor_dynamics=dynamics,
            controller=controller,
            safety_integration=safety,
        )

    assert safety.controller.scram_coordinator is safety_controller_coordinator
    assert safety.emergency_system.scram_coordinator is emergency_coordinator


@pytest.mark.parametrize("initial_fraction", [1.0, 0.4, 0.0])
@pytest.mark.parametrize("with_controller", [False, True])
@pytest.mark.parametrize("with_safety", [False, True])
def test_reset_restores_same_configured_power_across_compositions(
    initial_fraction,
    with_controller,
    with_safety,
):
    reactor = Reactor(rated_power_mw=100.0)
    reactor.set_power_fraction(initial_fraction)
    thermal = ThermalModel(initial_temperature_k=799.0)
    dynamics = ReactorDynamics(
        rated_power_mw=100.0,
        initial_power_fraction=initial_fraction,
        thermal_model=thermal,
    )
    safety = (
        SafetyIntegration(
            reactor=reactor,
            safety_system=build_safety_system(),
            reactor_dynamics=dynamics,
        )
        if with_safety
        else None
    )
    controller = (
        PlantController(reactor, reactor_dynamics=dynamics)
        if with_controller
        else None
    )
    telemetry = TelemetryCollector()
    simulation = PlantSimulation(
        reactor=reactor,
        thermal_model=thermal,
        reactor_dynamics=dynamics,
        controller=controller,
        safety_integration=safety,
        telemetry_collector=telemetry,
    )
    reactor.scram()
    dynamics.scram()

    state = simulation.reset()

    expected_power = 100.0 * initial_fraction
    assert reactor.state().power_mw == pytest.approx(expected_power)
    assert dynamics.state().power_mw == pytest.approx(expected_power)
    assert state.power_mw == pytest.approx(expected_power)
    assert dynamics.state().neutron_population == pytest.approx(initial_fraction)
    readings = {reading.variable: reading.value for reading in telemetry.readings}
    assert readings["reactor_power"] == pytest.approx(expected_power)
    assert readings["neutron_population"] == pytest.approx(initial_fraction)
    if controller is not None:
        assert controller.target_power_fraction == pytest.approx(initial_fraction)
        assert controller.power_control.state().position == pytest.approx(
            initial_fraction
        )


@pytest.mark.parametrize("initial_fraction", [0.0, 0.4])
@pytest.mark.parametrize("with_controller", [False, True])
@pytest.mark.parametrize("with_safety", [False, True])
def test_reset_without_dynamics_restores_initial_power_thermal_time_and_telemetry(
    monkeypatch,
    initial_fraction,
    with_controller,
    with_safety,
):
    reactor = Reactor(rated_power_mw=100.0)
    reactor.set_power_fraction(initial_fraction)
    thermal = ThermalModel(
        initial_temperature_k=700.0,
        thermal_capacity_mj_per_k=1.0,
    )
    safety = (
        SafetyIntegration(
            reactor=reactor,
            safety_system=build_safety_system(warning=750.0, critical=900.0),
        )
        if with_safety
        else None
    )
    controller = PlantController(reactor) if with_controller else None
    telemetry = TelemetryCollector()
    simulation = PlantSimulation(
        reactor=reactor,
        thermal_model=thermal,
        controller=controller,
        safety_integration=safety,
        telemetry_collector=telemetry,
    )
    coordinator = (
        controller.scram_coordinator
        if controller is not None
        else safety.controller.scram_coordinator
        if safety is not None
        else None
    )
    original_thermal_reset = thermal.reset
    thermal_reset_calls = 0

    def track_thermal_reset():
        nonlocal thermal_reset_calls
        thermal_reset_calls += 1
        if coordinator is not None:
            assert coordinator.status == ScramCoordinator.RESETTING
        original_thermal_reset()

    monkeypatch.setattr(thermal, "reset", track_thermal_reset)

    if initial_fraction == 0.0:
        thermal.temperature_k = 800.0
    simulation.step(dt_s=1.0, heat_removed_mw=0.0)
    assert thermal.temperature_k != pytest.approx(700.0)

    state = simulation.reset()

    assert state.time_s == pytest.approx(0.0)
    assert state.power_mw == pytest.approx(100.0 * initial_fraction)
    assert state.temperature_k == pytest.approx(700.0)
    assert thermal_reset_calls == 1
    assert reactor.state().power_mw == pytest.approx(100.0 * initial_fraction)
    assert thermal.temperature_k == pytest.approx(700.0)
    power_readings = [
        reading for reading in telemetry.readings
        if reading.variable == "reactor_power"
    ]
    temperature_readings = [
        reading for reading in telemetry.readings
        if reading.variable == "reactor_temperature"
    ]
    assert len(power_readings) == len(temperature_readings) == 1
    assert power_readings[0].timestamp_s == pytest.approx(0.0)
    assert power_readings[0].value == pytest.approx(
        100.0 * initial_fraction
    )
    assert temperature_readings[0].value == pytest.approx(700.0)
    if controller is not None:
        assert controller.target_power_fraction == pytest.approx(
            initial_fraction
        )
        assert controller.scram_coordinator.scram_latched is False
    if safety is not None:
        assert safety.emergency_system.state().active is False
        assert safety.controller.scram_coordinator.scram_latched is False


@pytest.mark.parametrize("with_controller", [False, True])
def test_reset_without_dynamics_rescrams_on_persistent_critical_pressure(
    with_controller,
):
    reactor = Reactor(rated_power_mw=100.0)
    reactor.set_power_fraction(1.0)
    thermal = ThermalModel(
        initial_temperature_k=700.0,
        thermal_capacity_mj_per_k=1.0,
    )
    safety_system = SafetySystem()
    safety_system.add_limit(
        SafetyLimit(name="Primary Pressure", warning=15.0, critical=16.0)
    )
    safety = SafetyIntegration(reactor, safety_system)
    power_cycle = build_power_cycle(pressure_mpa=15.5)
    controller = PlantController(reactor) if with_controller else None
    telemetry = TelemetryCollector()
    simulation = PlantSimulation(
        reactor=reactor,
        thermal_model=thermal,
        power_cycle=power_cycle,
        controller=controller,
        safety_integration=safety,
        telemetry_collector=telemetry,
    )
    power_cycle.coolant.pressure_mpa = 16.5

    simulation.step(dt_s=0.1, heat_removed_mw=0.0)
    assert safety.emergency_system.state().active is True
    assert reactor.state().power_mw == pytest.approx(0.0)

    state = simulation.reset()

    assert safety.emergency_system.state().active is True
    assert state.time_s == pytest.approx(0.0)
    assert state.power_mw == pytest.approx(0.0)
    assert state.temperature_k == pytest.approx(700.0)
    assert state.net_electrical_power_mw <= 0.0
    assert reactor.state().power_mw == pytest.approx(0.0)
    assert safety.controller.scram_coordinator.scram_latched is True
    power_readings = [
        reading for reading in telemetry.readings
        if reading.variable == "reactor_power"
    ]
    assert len(power_readings) == 1
    assert power_readings[0].timestamp_s == pytest.approx(0.0)
    assert power_readings[0].value == pytest.approx(0.0)


@pytest.mark.parametrize("failed_component", ["reactor", "dynamics", "both"])
def test_scram_partial_failure_retries_only_unconfirmed_models(
    monkeypatch,
    failed_component,
):
    reactor, dynamics, _, _ = build_dynamic_plant()
    coordinator = ScramCoordinator(reactor, dynamics)
    calls = {"reactor": 0, "dynamics": 0}
    reactor_scram = reactor.scram
    dynamics_scram = dynamics.scram

    def maybe_fail_reactor():
        calls["reactor"] += 1
        if failed_component in {"reactor", "both"} and calls["reactor"] == 1:
            raise OSError("reactor did not accept SCRAM")
        reactor_scram()

    def maybe_fail_dynamics():
        calls["dynamics"] += 1
        if failed_component in {"dynamics", "both"} and calls["dynamics"] == 1:
            raise OSError("dynamics did not accept SCRAM")
        dynamics_scram()

    monkeypatch.setattr(reactor, "scram", maybe_fail_reactor)
    monkeypatch.setattr(dynamics, "scram", maybe_fail_dynamics)

    with pytest.raises(ScramCoordinatorError):
        coordinator.scram()

    assert coordinator.status == ScramCoordinator.FAILED
    assert coordinator.scram_latched is True
    with pytest.raises(RuntimeError, match="reset físico"):
        coordinator.reset()

    assert coordinator.scram() is True
    assert coordinator.status == ScramCoordinator.COMPLETE
    assert calls == {
        "reactor": 2 if failed_component in {"reactor", "both"} else 1,
        "dynamics": 2 if failed_component in {"dynamics", "both"} else 1,
    }
    assert reactor.state().power_mw == pytest.approx(0.0)
    assert dynamics.state().power_mw == pytest.approx(0.0)


def test_critical_scram_failure_keeps_emergency_active_and_is_retryable(
    monkeypatch,
):
    reactor, dynamics, _, safety = build_dynamic_plant()
    reactor_calls = 0
    dynamics_calls = 0
    original_reactor_scram = reactor.scram
    original_dynamics_scram = dynamics.scram

    def count_reactor_scram():
        nonlocal reactor_calls
        reactor_calls += 1
        original_reactor_scram()

    def fail_dynamics_once():
        nonlocal dynamics_calls
        dynamics_calls += 1
        if dynamics_calls == 1:
            raise OSError("temporary dynamics failure")
        original_dynamics_scram()

    monkeypatch.setattr(reactor, "scram", count_reactor_scram)
    monkeypatch.setattr(dynamics, "scram", fail_dynamics_once)

    with pytest.raises(ScramCoordinatorError):
        safety.evaluate({"Core Temperature": 802.0})

    assert safety.emergency_system.state().active is True
    assert safety.emergency_system.state().reactor_scrammed is False
    assert safety.controller.scram_coordinator.status == ScramCoordinator.FAILED
    assert reactor.state().power_mw == pytest.approx(0.0)
    assert dynamics.state().power_mw == pytest.approx(100.0)

    safety.evaluate({"Core Temperature": 802.0})

    assert safety.emergency_system.state().reactor_scrammed is True
    assert safety.controller.scram_coordinator.status == ScramCoordinator.COMPLETE
    assert reactor_calls == 1
    assert dynamics_calls == 2
    assert dynamics.state().power_mw == pytest.approx(0.0)


def test_simulation_does_not_publish_successful_zero_after_partial_scram(
    monkeypatch,
):
    reactor, dynamics, thermal, safety = build_dynamic_plant()
    telemetry = TelemetryCollector()
    simulation = PlantSimulation(
        reactor=reactor,
        thermal_model=thermal,
        reactor_dynamics=dynamics,
        safety_integration=safety,
        telemetry_collector=telemetry,
    )
    thermal.temperature_k = 802.0

    def fail_dynamics_scram():
        raise OSError("dynamics rejected SCRAM")

    monkeypatch.setattr(dynamics, "scram", fail_dynamics_scram)

    with pytest.raises(ScramCoordinatorError, match="SCRAM de SCRAM"):
        simulation.step(dt_s=0.1, heat_removed_mw=0.0)

    assert safety.emergency_system.state().active is True
    assert safety.controller.scram_coordinator.status == ScramCoordinator.FAILED
    assert reactor.state().power_mw == pytest.approx(0.0)
    assert dynamics.state().power_mw > 0.0
    state = simulation.state()
    assert state.power_mw is None
    assert state.reactor_status == "scram_partial"
    assert state.reactor_power_mw == pytest.approx(reactor.state().power_mw)
    assert state.reactor_dynamics_power_mw == pytest.approx(
        dynamics.state().power_mw
    )
    assert state.reactor_scram_confirmed is True
    assert state.reactor_dynamics_scram_confirmed is False
    assert state.scram_complete is False
    assert state.scram_partial is True
    reactor_readings = [
        reading
        for reading in telemetry.readings
        if reading.variable == "reactor_power"
    ]
    assert reactor_readings == []
    model_power = {
        reading.variable: reading.value
        for reading in telemetry.readings
        if reading.variable in {"reactor_model_power", "reactor_dynamics_power"}
    }
    assert model_power["reactor_model_power"] == pytest.approx(0.0)
    assert model_power["reactor_dynamics_power"] == pytest.approx(
        dynamics.state().power_mw
    )


def test_simulation_retries_partial_scram_before_advancing_next_step(
    monkeypatch,
):
    reactor, dynamics, thermal, safety = build_dynamic_plant()
    controller = PlantController(reactor, reactor_dynamics=dynamics)
    simulation = PlantSimulation(
        reactor=reactor,
        thermal_model=thermal,
        reactor_dynamics=dynamics,
        controller=controller,
        safety_integration=safety,
    )
    reactor_scram = reactor.scram
    dynamics_scram = dynamics.scram
    calls = {"reactor": 0, "dynamics": 0}

    def count_reactor_scram():
        calls["reactor"] += 1
        reactor_scram()

    def fail_dynamics_once():
        calls["dynamics"] += 1
        if calls["dynamics"] == 1:
            raise OSError("temporary dynamics failure")
        dynamics_scram()

    monkeypatch.setattr(reactor, "scram", count_reactor_scram)
    monkeypatch.setattr(dynamics, "scram", fail_dynamics_once)
    thermal.temperature_k = 802.0

    with pytest.raises(ScramCoordinatorError):
        simulation.step(dt_s=0.1, heat_removed_mw=0.0)

    assert controller.scram_coordinator.status == ScramCoordinator.FAILED
    time_before_retry = dynamics.state().time_s
    thermal.temperature_k = 799.0

    state = simulation.step(dt_s=0.5, heat_removed_mw=0.0)

    assert state.power_mw == pytest.approx(0.0)
    assert dynamics.state().power_mw == pytest.approx(0.0)
    assert dynamics.state().time_s == pytest.approx(time_before_retry)
    assert controller.scram_coordinator.status == ScramCoordinator.COMPLETE
    assert calls == {"reactor": 1, "dynamics": 2}


def test_scram_coordinator_serializes_concurrent_requests(monkeypatch):
    reactor, dynamics, _, _ = build_dynamic_plant()
    coordinator = ScramCoordinator(reactor, dynamics)
    worker_count = 8
    start = Barrier(worker_count + 1)
    all_attempting = Event()
    reactor_entered = Event()
    release_reactor = Event()
    attempt_lock = Lock()
    attempts = 0
    calls = {"reactor": 0, "dynamics": 0}
    original_reactor_scram = reactor.scram
    original_dynamics_scram = dynamics.scram

    def blocked_reactor_scram():
        calls["reactor"] += 1
        reactor_entered.set()
        if not release_reactor.wait(timeout=5):
            raise TimeoutError("test did not release Reactor SCRAM")
        original_reactor_scram()

    def count_dynamics_scram():
        calls["dynamics"] += 1
        original_dynamics_scram()

    monkeypatch.setattr(reactor, "scram", blocked_reactor_scram)
    monkeypatch.setattr(dynamics, "scram", count_dynamics_scram)
    results = []
    failures = []

    def request_scram():
        nonlocal attempts
        start.wait(timeout=5)
        with attempt_lock:
            attempts += 1
            if attempts == worker_count:
                all_attempting.set()
        try:
            results.append(coordinator.scram())
        except Exception as error:  # pragma: no cover - asserted below
            failures.append(error)

    threads = [Thread(target=request_scram) for _ in range(worker_count)]
    for thread in threads:
        thread.start()
    start.wait(timeout=5)
    assert reactor_entered.wait(timeout=5)
    assert all_attempting.wait(timeout=5)
    release_reactor.set()
    for thread in threads:
        thread.join(timeout=5)
        assert not thread.is_alive()

    assert failures == []
    assert results.count(True) == 1
    assert results.count(False) == worker_count - 1
    assert calls == {"reactor": 1, "dynamics": 1}
    assert coordinator.status == ScramCoordinator.COMPLETE


def test_reset_waits_for_scram_and_runs_under_coordinator_lock(monkeypatch):
    reactor, dynamics, _, _ = build_dynamic_plant()
    coordinator = ScramCoordinator(reactor, dynamics)
    reactor_entered = Event()
    release_reactor = Event()
    reset_attempting = Event()
    events = []
    original_reactor_scram = reactor.scram

    def blocked_reactor_scram():
        reactor_entered.set()
        if not release_reactor.wait(timeout=5):
            raise TimeoutError("test did not release Reactor SCRAM")
        original_reactor_scram()
        events.append("reactor_scram")

    monkeypatch.setattr(reactor, "scram", blocked_reactor_scram)
    scram_thread = Thread(target=coordinator.scram)
    scram_thread.start()
    assert reactor_entered.wait(timeout=5)

    def reset_operation():
        reset_attempting.set()

        def reset_models():
            dynamics_state = dynamics.reset()
            reactor.set_power_fraction(dynamics_state.power_fraction)
            events.append("physical_reset")

        coordinator.reset(reset_models)

    reset_thread = Thread(target=reset_operation)
    reset_thread.start()
    assert reset_attempting.wait(timeout=5)
    release_reactor.set()
    scram_thread.join(timeout=5)
    reset_thread.join(timeout=5)

    assert not scram_thread.is_alive()
    assert not reset_thread.is_alive()
    assert events == ["reactor_scram", "physical_reset"]
    assert coordinator.status == ScramCoordinator.READY
    assert coordinator.scram_latched is False
    assert reactor.state().power_mw == pytest.approx(100.0)
    assert dynamics.state().power_mw == pytest.approx(100.0)


def test_failed_physical_reset_retains_latch_and_rescrams_models(monkeypatch):
    reactor, dynamics, thermal, _ = build_dynamic_plant()
    controller = PlantController(reactor, reactor_dynamics=dynamics)
    controller.scram(timestamp_s=1.0)
    original_reset = dynamics.reset
    calls = 0

    def fail_once():
        nonlocal calls
        calls += 1
        if calls == 1:
            raise OSError("reset failed")
        return original_reset()

    monkeypatch.setattr(dynamics, "reset", fail_once)

    with pytest.raises(ScramCoordinatorError, match="Reset de SCRAM"):
        controller.reset()

    assert controller.scram_coordinator.status == ScramCoordinator.RESET_FAILED
    assert controller.scram_coordinator.scram_latched is True
    assert reactor.state().power_mw == pytest.approx(0.0)
    assert dynamics.state().power_mw == pytest.approx(0.0)

    controller.reset()
    assert controller.scram_coordinator.status == ScramCoordinator.READY
    assert reactor.state().power_mw == pytest.approx(100.0)
    assert dynamics.state().power_mw == pytest.approx(100.0)


def test_scram_after_failed_reset_does_not_repeat_confirmed_orders(monkeypatch):
    reactor, dynamics, _, _ = build_dynamic_plant()
    coordinator = ScramCoordinator(reactor, dynamics)
    calls = count_scram_calls(monkeypatch, reactor, dynamics)
    coordinator.scram()

    def fail_reset():
        raise OSError("reset failed")

    with pytest.raises(ScramCoordinatorError):
        coordinator.reset(fail_reset)

    assert calls == {"reactor": 2, "dynamics": 2}
    assert coordinator.status == ScramCoordinator.RESET_FAILED

    assert coordinator.scram() is True

    assert calls == {"reactor": 2, "dynamics": 2}
    assert coordinator.status == ScramCoordinator.COMPLETE


def test_plant_simulation_scram_publishes_when_actuator_update_fails(
    monkeypatch,
):
    reactor, dynamics, thermal, _ = build_dynamic_plant()
    controller = PlantController(reactor, reactor_dynamics=dynamics)
    telemetry = TelemetryCollector()
    simulation = PlantSimulation(
        reactor=reactor,
        thermal_model=thermal,
        reactor_dynamics=dynamics,
        controller=controller,
        telemetry_collector=telemetry,
    )

    def fail_actuator(*, position, timestamp_s):
        raise OSError("actuator unavailable")

    monkeypatch.setattr(controller.scram_actuator, "set_position", fail_actuator)

    with pytest.raises(OSError, match="actuator unavailable"):
        simulation.scram()

    assert reactor.state().power_mw == pytest.approx(0.0)
    assert dynamics.state().power_mw == pytest.approx(0.0)
    assert simulation.state().power_mw == pytest.approx(0.0)
    readings = [
        reading.value
        for reading in telemetry.readings
        if reading.variable == "reactor_power"
    ]
    assert readings[-1] == pytest.approx(0.0)


def test_simulation_reset_failure_keeps_scram_state_visible(monkeypatch):
    reactor, dynamics, thermal, _ = build_dynamic_plant()
    controller = PlantController(reactor, reactor_dynamics=dynamics)
    telemetry = TelemetryCollector()
    simulation = PlantSimulation(
        reactor=reactor,
        thermal_model=thermal,
        reactor_dynamics=dynamics,
        controller=controller,
        telemetry_collector=telemetry,
    )
    controller.scram(timestamp_s=1.0)
    simulation.step(dt_s=0.1, heat_removed_mw=0.0)
    reading_count_before_reset = len(telemetry.readings)
    original_reset = dynamics.reset

    def fail_reset():
        raise OSError("reset failed")

    monkeypatch.setattr(dynamics, "reset", fail_reset)

    with pytest.raises(ScramCoordinatorError, match="Reset de SCRAM"):
        simulation.reset()

    assert simulation.state().power_mw == pytest.approx(0.0)
    assert dynamics.state().power_mw == pytest.approx(0.0)
    assert controller.scram_coordinator.scram_latched is True
    new_power_readings = [
        reading
        for reading in telemetry.readings[reading_count_before_reset:]
        if reading.variable == "reactor_power"
    ]
    assert len(new_power_readings) == 1
    assert new_power_readings[0].value == pytest.approx(0.0)

    monkeypatch.setattr(dynamics, "reset", original_reset)


def test_manual_scram_then_automatic_scram_uses_one_shared_order(
    monkeypatch,
):
    reactor, dynamics, thermal, safety = build_dynamic_plant()
    controller = PlantController(reactor, reactor_dynamics=dynamics)
    simulation = PlantSimulation(
        reactor=reactor,
        thermal_model=thermal,
        reactor_dynamics=dynamics,
        controller=controller,
        safety_integration=safety,
    )
    calls = count_scram_calls(monkeypatch, reactor, dynamics)

    controller.scram(timestamp_s=1.0)
    thermal.temperature_k = 802.0
    state = simulation.step(dt_s=0.1, heat_removed_mw=0.0)

    assert reactor.state().power_mw == pytest.approx(0.0)
    assert dynamics.state().power_mw == pytest.approx(0.0)
    assert dynamics.state().neutron_population == pytest.approx(0.0)
    assert state.power_mw == pytest.approx(0.0)
    assert state.reactor_status == "shutdown"
    assert state.neutron_population == pytest.approx(0.0)
    assert controller.scram_actuator.state().position == pytest.approx(1.0)
    assert calls == {"reactor": 1, "dynamics": 1}


def test_automatic_scram_then_manual_scram_uses_one_shared_order(
    monkeypatch,
):
    reactor, dynamics, thermal, safety = build_dynamic_plant()
    controller = PlantController(reactor, reactor_dynamics=dynamics)
    simulation = PlantSimulation(
        reactor=reactor,
        thermal_model=thermal,
        reactor_dynamics=dynamics,
        controller=controller,
        safety_integration=safety,
    )
    calls = count_scram_calls(monkeypatch, reactor, dynamics)

    thermal.temperature_k = 802.0
    automatic_state = simulation.step(dt_s=0.1, heat_removed_mw=0.0)
    controller.scram(timestamp_s=automatic_state.time_s)

    assert automatic_state.power_mw == pytest.approx(0.0)
    assert automatic_state.reactor_status == "shutdown"
    assert dynamics.state().neutron_population == pytest.approx(0.0)
    assert controller.scram_actuator.state().position == pytest.approx(1.0)
    assert calls == {"reactor": 1, "dynamics": 1}


def test_shutdown_power_does_not_count_as_prior_scram(monkeypatch):
    reactor = Reactor(rated_power_mw=100.0)
    dynamics = ReactorDynamics(
        rated_power_mw=100.0,
        initial_power_fraction=0.0,
    )
    safety = SafetyIntegration(
        reactor=reactor,
        safety_system=build_safety_system(),
    )
    controller = PlantController(reactor, reactor_dynamics=dynamics)
    PlantSimulation(
        reactor=reactor,
        thermal_model=dynamics.thermal_model,
        reactor_dynamics=dynamics,
        controller=controller,
        safety_integration=safety,
    )
    calls = count_scram_calls(monkeypatch, reactor, dynamics)

    assert reactor.state().power_mw == pytest.approx(0.0)
    assert dynamics.state().power_mw == pytest.approx(0.0)
    assert controller.scram_coordinator.scram_confirmed is False

    safety.evaluate({"Core Temperature": 802.0})

    assert reactor.state().power_mw == pytest.approx(0.0)
    assert dynamics.state().power_mw == pytest.approx(0.0)
    assert dynamics.state().neutron_population == pytest.approx(0.0)
    assert calls == {"reactor": 1, "dynamics": 1}


def test_automatic_scram_recomputes_cycle_at_zero_power():
    reactor, dynamics, thermal, safety = build_dynamic_plant()
    power_cycle = build_power_cycle()
    simulation = PlantSimulation(
        reactor=reactor,
        thermal_model=thermal,
        power_cycle=power_cycle,
        reactor_dynamics=dynamics,
        safety_integration=safety,
    )

    state = simulation.step(dt_s=0.1, heat_removed_mw=0.0)

    assert state.power_mw == pytest.approx(0.0)
    assert state.electrical_power_mw == pytest.approx(0.0)
    assert state.net_electrical_power_mw <= 0.0
    assert state.transferred_power_mw == pytest.approx(0.0)
    assert state.steam_power_mw == pytest.approx(0.0)
    assert state.mechanical_power_mw == pytest.approx(0.0)
    assert state.energy_balance is None
    assert state.temperature_k == pytest.approx(thermal.temperature_k)
    assert state.temperature_k > thermal.initial_temperature_k
    assert state.coolant_outlet_temperature_k == pytest.approx(
        power_cycle.coolant.inlet_temperature_k
    )


def test_composed_scram_references_cannot_be_reconfigured():
    reactor, dynamics, thermal, safety = build_dynamic_plant()
    controller = PlantController(reactor, reactor_dynamics=dynamics)
    simulation = PlantSimulation(
        reactor=reactor,
        thermal_model=thermal,
        reactor_dynamics=dynamics,
        controller=controller,
        safety_integration=safety,
    )
    replacement_dynamics = ReactorDynamics(rated_power_mw=100.0)
    replacement_coordinator = ScramCoordinator(reactor, dynamics)

    with pytest.raises(RuntimeError, match="después de componer"):
        controller.set_reactor_dynamics(replacement_dynamics)
    with pytest.raises(RuntimeError, match="después de componer"):
        safety.set_reactor_dynamics(replacement_dynamics)
    with pytest.raises(RuntimeError, match="después de componer"):
        safety.set_scram_coordinator(replacement_coordinator)
    with pytest.raises(RuntimeError, match="después de componer"):
        simulation.reactor_dynamics = replacement_dynamics
    with pytest.raises(RuntimeError, match="después de componer"):
        controller.scram_coordinator = replacement_coordinator
    with pytest.raises(RuntimeError, match="después de componer"):
        safety.emergency_system.scram_coordinator = replacement_coordinator

    assert simulation.reactor_dynamics is dynamics
    assert controller.reactor_dynamics is dynamics
    assert controller.scram_coordinator.reactor_dynamics is dynamics
    assert safety.controller.scram_coordinator is controller.scram_coordinator
    assert safety.emergency_system.scram_coordinator is controller.scram_coordinator
    with pytest.raises(RuntimeError, match="ya pertenece a otra"):
        PlantSimulation(
            reactor=reactor,
            thermal_model=thermal,
            reactor_dynamics=dynamics,
            controller=controller,
            safety_integration=safety,
        )


def test_reconfiguration_before_composition_remains_available():
    reactor = Reactor(rated_power_mw=100.0)
    reactor.set_power_fraction(1.0)
    dynamics = ReactorDynamics(rated_power_mw=100.0)
    replacement = ReactorDynamics(rated_power_mw=100.0)
    controller = PlantController(reactor)
    safety = SafetyIntegration(reactor, build_safety_system())

    controller.set_reactor_dynamics(dynamics)
    safety.set_reactor_dynamics(dynamics)
    safety.set_scram_coordinator(controller.scram_coordinator)

    simulation = PlantSimulation(
        reactor=reactor,
        thermal_model=dynamics.thermal_model,
        reactor_dynamics=dynamics,
        controller=controller,
        safety_integration=safety,
    )

    with pytest.raises(RuntimeError, match="después de componer"):
        safety.set_reactor_dynamics(replacement)
    assert simulation.reactor_dynamics is dynamics


def test_failed_composition_preflight_leaves_every_reference_unchanged():
    reactor, dynamics, thermal, safety = build_dynamic_plant()
    controller = PlantController(reactor)
    replacement_dynamics = ReactorDynamics(rated_power_mw=100.0)
    safety_coordinator = safety.controller.scram_coordinator

    with pytest.raises(ValueError, match="instancias distintas"):
        PlantSimulation(
            reactor=reactor,
            thermal_model=thermal,
            reactor_dynamics=replacement_dynamics,
            controller=controller,
            safety_integration=safety,
        )

    assert controller.reactor_dynamics is None
    assert controller.scram_coordinator.reactor_dynamics is None
    assert safety.controller.reactor_dynamics is dynamics
    assert safety.controller.scram_coordinator is safety_coordinator
    assert safety.emergency_system.scram_coordinator is safety_coordinator

    simulation = PlantSimulation(
        reactor=reactor,
        thermal_model=thermal,
        reactor_dynamics=dynamics,
        controller=controller,
        safety_integration=safety,
    )
    assert simulation.reactor_dynamics is dynamics
    assert controller.scram_coordinator is safety.controller.scram_coordinator
    assert controller.scram_coordinator is safety.emergency_system.scram_coordinator


def test_failed_initialization_does_not_leave_phantom_component_owners(
    monkeypatch,
):
    reactor, dynamics, thermal, safety = build_dynamic_plant()
    controller = PlantController(reactor)

    def fail_initial_evaluation(*args, **kwargs):
        raise OSError("initial safety evaluation failed")

    monkeypatch.setattr(safety, "evaluate", fail_initial_evaluation)
    with pytest.raises(OSError, match="initial safety evaluation failed"):
        PlantSimulation(
            reactor=reactor,
            thermal_model=thermal,
            reactor_dynamics=dynamics,
            controller=controller,
            safety_integration=safety,
        )

    components = (
        controller,
        controller.scram_coordinator,
        safety,
        safety.controller,
        safety.controller.scram_coordinator,
        safety.emergency_system,
    )
    assert all(
        getattr(component, "_plant_composition_owner", None) is None
        for component in components
    )

    monkeypatch.undo()
    simulation = PlantSimulation(
        reactor=reactor,
        thermal_model=thermal,
        reactor_dynamics=dynamics,
        controller=controller,
        safety_integration=safety,
    )
    assert simulation.controller is controller
    assert all(
        component._plant_composition_owner is simulation
        for component in components
    )


def test_link_commit_failure_rolls_back_all_component_references(monkeypatch):
    reactor, dynamics, thermal, safety = build_dynamic_plant()
    controller = PlantController(reactor)
    old_safety_coordinator = safety.controller.scram_coordinator
    old_emergency_coordinator = safety.emergency_system.scram_coordinator
    original_set_coordinator = safety.emergency_system.set_scram_coordinator

    def fail_after_emergency_rebind(coordinator):
        original_set_coordinator(coordinator)
        raise OSError("injected link commit failure")

    monkeypatch.setattr(
        safety.emergency_system,
        "set_scram_coordinator",
        fail_after_emergency_rebind,
    )
    with pytest.raises(OSError, match="injected link commit failure"):
        PlantSimulation(
            reactor=reactor,
            thermal_model=thermal,
            reactor_dynamics=dynamics,
            controller=controller,
            safety_integration=safety,
        )

    assert controller.reactor_dynamics is None
    assert controller.scram_coordinator.reactor_dynamics is None
    assert safety.controller.scram_coordinator is old_safety_coordinator
    assert safety.controller.reactor_dynamics is dynamics
    assert safety.controller.scram_coordinator.reactor_dynamics is dynamics
    assert safety.emergency_system.scram_coordinator is old_emergency_coordinator

    monkeypatch.undo()
    simulation = PlantSimulation(
        reactor=reactor,
        thermal_model=thermal,
        reactor_dynamics=dynamics,
        controller=controller,
        safety_integration=safety,
    )
    assert simulation.controller is controller
    assert controller.reactor_dynamics is dynamics
    assert safety.controller.scram_coordinator is controller.scram_coordinator
    assert safety.emergency_system.scram_coordinator is controller.scram_coordinator


def test_failed_owner_binding_rolls_back_and_allows_later_construction(
    monkeypatch,
):
    reactor, dynamics, thermal, safety = build_dynamic_plant()
    controller = PlantController(reactor, reactor_dynamics=dynamics)
    emergency = safety.emergency_system
    original_bind = emergency._bind_to_plant

    def bind_then_fail(owner):
        original_bind(owner)
        raise OSError("injected binding commit failure")

    monkeypatch.setattr(emergency, "_bind_to_plant", bind_then_fail)
    with pytest.raises(OSError, match="injected binding commit failure"):
        PlantSimulation(
            reactor=reactor,
            thermal_model=thermal,
            reactor_dynamics=dynamics,
            controller=controller,
            safety_integration=safety,
        )

    components = (
        controller,
        controller.scram_coordinator,
        safety,
        safety.controller,
        safety.controller.scram_coordinator,
        emergency,
    )
    assert all(
        getattr(component, "_plant_composition_owner", None) is None
        for component in components
    )

    monkeypatch.undo()
    simulation = PlantSimulation(
        reactor=reactor,
        thermal_model=thermal,
        reactor_dynamics=dynamics,
        controller=controller,
        safety_integration=safety,
    )
    assert all(component._plant_composition_owner is simulation for component in components)


def test_two_concurrent_constructions_with_shared_components_serialize(
    monkeypatch,
):
    reactor, dynamics, thermal, safety = build_dynamic_plant()
    controller = PlantController(reactor, reactor_dynamics=dynamics)
    entered_evaluation = Event()
    release_evaluation = Event()
    second_attempting = Event()
    original_evaluate = safety.evaluate
    evaluate_calls = 0
    evaluate_lock = Lock()
    simulations = []
    errors = []

    def paused_first_evaluation(*args, **kwargs):
        nonlocal evaluate_calls
        with evaluate_lock:
            evaluate_calls += 1
            first = evaluate_calls == 1
        if first:
            entered_evaluation.set()
            assert release_evaluation.wait(timeout=5)
        return original_evaluate(*args, **kwargs)

    monkeypatch.setattr(safety, "evaluate", paused_first_evaluation)

    def construct():
        try:
            simulations.append(
                PlantSimulation(
                    reactor=reactor,
                    thermal_model=thermal,
                    reactor_dynamics=dynamics,
                    controller=controller,
                    safety_integration=safety,
                )
            )
        except Exception as error:
            errors.append(error)

    first = Thread(target=construct)
    first.start()
    assert entered_evaluation.wait(timeout=5)

    def construct_second():
        second_attempting.set()
        construct()

    second = Thread(target=construct_second)
    second.start()
    assert second_attempting.wait(timeout=5)
    release_evaluation.set()
    first.join(timeout=5)
    second.join(timeout=5)

    assert not first.is_alive()
    assert not second.is_alive()
    assert len(simulations) == 1
    assert len(errors) == 1
    assert isinstance(errors[0], RuntimeError)
    assert "ya pertenece a otra" in str(errors[0])
    assert controller._plant_composition_owner is simulations[0]
    assert safety._plant_composition_owner is simulations[0]


def test_composition_serializes_constructor_against_reference_setter(
    monkeypatch,
):
    reactor = Reactor(rated_power_mw=100.0)
    reactor.set_power_fraction(0.4)
    thermal = ThermalModel()
    dynamics = ReactorDynamics(
        rated_power_mw=100.0,
        initial_power_fraction=0.4,
        thermal_model=thermal,
    )
    replacement = ReactorDynamics(
        rated_power_mw=100.0,
        initial_power_fraction=0.4,
        thermal_model=thermal,
    )
    controller = PlantController(reactor, reactor_dynamics=dynamics)
    setter_reached = Event()
    release_constructor = Event()
    setter_attempting = Event()
    constructor_result = []
    failures = []
    original_setter = controller.set_reactor_dynamics

    def pause_constructor_setter(candidate):
        original_setter(candidate)
        setter_reached.set()
        assert release_constructor.wait(timeout=5)

    monkeypatch.setattr(controller, "set_reactor_dynamics", pause_constructor_setter)

    def construct_simulation():
        try:
            constructor_result.append(
                PlantSimulation(
                    reactor=reactor,
                    thermal_model=thermal,
                    controller=controller,
                )
            )
        except Exception as error:
            failures.append(error)

    def attempt_reconfiguration():
        setter_attempting.set()
        try:
            controller.set_reactor_dynamics(replacement)
        except Exception as error:
            failures.append(error)

    constructor_worker = Thread(target=construct_simulation)
    constructor_worker.start()
    assert setter_reached.wait(timeout=5)
    mutation_worker = Thread(target=attempt_reconfiguration)
    mutation_worker.start()
    assert setter_attempting.wait(timeout=5)
    release_constructor.set()
    constructor_worker.join(timeout=5)
    mutation_worker.join(timeout=5)

    assert not constructor_worker.is_alive()
    assert not mutation_worker.is_alive()
    assert len(constructor_result) == 1
    assert len(failures) == 1
    assert isinstance(failures[0], RuntimeError)
    assert "después de componer" in str(failures[0])
    simulation = constructor_result[0]
    assert simulation.reactor_dynamics is dynamics
    assert controller.reactor_dynamics is dynamics
    assert controller.scram_coordinator.reactor_dynamics is dynamics


def test_composition_cannot_be_reconfigured_during_a_step(monkeypatch):
    reactor, dynamics, thermal, safety = build_dynamic_plant()
    controller = PlantController(reactor, reactor_dynamics=dynamics)
    simulation = PlantSimulation(
        reactor=reactor,
        thermal_model=thermal,
        reactor_dynamics=dynamics,
        controller=controller,
        safety_integration=safety,
    )
    entered_step = Event()
    release_step = Event()
    original_step = dynamics.step

    def blocked_step(*, dt_s, heat_removed_mw, external_reactivity=None):
        entered_step.set()
        assert release_step.wait(timeout=5)
        return original_step(
            dt_s=dt_s,
            heat_removed_mw=heat_removed_mw,
            external_reactivity=external_reactivity,
        )

    monkeypatch.setattr(dynamics, "step", blocked_step)
    failures = []

    def step_simulation():
        try:
            simulation.step(dt_s=0.1, heat_removed_mw=0.0)
        except Exception as error:
            failures.append(error)

    worker = Thread(target=step_simulation)
    worker.start()
    assert entered_step.wait(timeout=5)

    with pytest.raises(RuntimeError, match="después de componer"):
        safety.set_reactor_dynamics(ReactorDynamics(rated_power_mw=100.0))

    release_step.set()
    worker.join(timeout=5)
    assert not worker.is_alive()
    assert failures == []
    assert simulation.reactor_dynamics is dynamics


def test_composition_cannot_be_reconfigured_during_scram(monkeypatch):
    reactor, dynamics, thermal, safety = build_dynamic_plant()
    controller = PlantController(reactor, reactor_dynamics=dynamics)
    simulation = PlantSimulation(
        reactor=reactor,
        thermal_model=thermal,
        reactor_dynamics=dynamics,
        controller=controller,
        safety_integration=safety,
    )
    entered_scram = Event()
    release_scram = Event()
    original_scram = reactor.scram
    failures = []

    def blocked_scram():
        entered_scram.set()
        assert release_scram.wait(timeout=5)
        original_scram()

    def trigger_scram():
        try:
            simulation.scram()
        except Exception as error:
            failures.append(error)

    monkeypatch.setattr(reactor, "scram", blocked_scram)
    worker = Thread(target=trigger_scram)
    worker.start()
    assert entered_scram.wait(timeout=5)

    with pytest.raises(RuntimeError, match="después de componer"):
        safety.set_reactor_dynamics(ReactorDynamics(rated_power_mw=100.0))

    release_scram.set()
    worker.join(timeout=5)
    assert not worker.is_alive()
    assert failures == []
    assert controller.scram_coordinator.scram_confirmed is True
    assert simulation.reactor_dynamics is dynamics


def test_composition_cannot_be_reconfigured_during_reset(monkeypatch):
    reactor, dynamics, thermal, safety = build_dynamic_plant()
    controller = PlantController(reactor, reactor_dynamics=dynamics)
    simulation = PlantSimulation(
        reactor=reactor,
        thermal_model=thermal,
        reactor_dynamics=dynamics,
        controller=controller,
        safety_integration=safety,
    )
    controller.scram(timestamp_s=0.0)
    entered_reset = Event()
    release_reset = Event()
    mutation_attempting = Event()
    original_reset = dynamics.reset
    failures = []

    def blocked_reset():
        entered_reset.set()
        assert release_reset.wait(timeout=5)
        return original_reset()

    def reset_simulation():
        try:
            simulation.reset()
        except Exception as error:
            failures.append(error)

    def reconfigure_controller():
        mutation_attempting.set()
        try:
            controller.set_reactor_dynamics(
                ReactorDynamics(rated_power_mw=100.0)
            )
        except Exception as error:
            failures.append(error)

    monkeypatch.setattr(dynamics, "reset", blocked_reset)
    reset_worker = Thread(target=reset_simulation)
    reset_worker.start()
    assert entered_reset.wait(timeout=5)
    mutation_worker = Thread(target=reconfigure_controller)
    mutation_worker.start()
    assert mutation_attempting.wait(timeout=5)
    release_reset.set()
    reset_worker.join(timeout=5)
    mutation_worker.join(timeout=5)

    assert not reset_worker.is_alive()
    assert not mutation_worker.is_alive()
    assert len(failures) == 1
    assert isinstance(failures[0], RuntimeError)
    assert "después de componer" in str(failures[0])
    assert simulation.reactor_dynamics is dynamics
    assert reactor.state().power_mw == pytest.approx(dynamics.state().power_mw)


def test_automatic_scram_publishes_zero_power_before_actuator_failure(
    monkeypatch,
):
    reactor, dynamics, thermal, safety = build_dynamic_plant()
    controller = PlantController(reactor, reactor_dynamics=dynamics)
    telemetry = TelemetryCollector()
    simulation = PlantSimulation(
        reactor=reactor,
        thermal_model=thermal,
        reactor_dynamics=dynamics,
        controller=controller,
        safety_integration=safety,
        telemetry_collector=telemetry,
    )

    def fail_actuator(*, position, timestamp_s):
        raise OSError("automatic actuator unavailable")

    monkeypatch.setattr(controller.scram_actuator, "set_position", fail_actuator)
    thermal.temperature_k = 802.0

    with pytest.raises(OSError, match="automatic actuator unavailable"):
        simulation.step(dt_s=0.1, heat_removed_mw=0.0)

    assert controller.scram_coordinator.scram_confirmed is True
    assert reactor.state().power_mw == pytest.approx(0.0)
    assert dynamics.state().power_mw == pytest.approx(0.0)
    assert simulation.state().power_mw == pytest.approx(0.0)
    assert controller.scram_actuator.state().position == pytest.approx(0.0)
    power_readings = [
        reading.value
        for reading in telemetry.readings
        if reading.variable == "reactor_power"
    ]
    assert power_readings[-1] == pytest.approx(0.0)


def test_initial_automatic_scram_publishes_before_actuator_failure(monkeypatch):
    reactor, dynamics, thermal, safety = build_dynamic_plant(
        initial_temperature_k=802.0
    )
    controller = PlantController(reactor, reactor_dynamics=dynamics)
    telemetry = TelemetryCollector()

    def fail_actuator(*, position, timestamp_s):
        raise OSError("initial actuator unavailable")

    monkeypatch.setattr(controller.scram_actuator, "set_position", fail_actuator)

    with pytest.raises(OSError, match="initial actuator unavailable"):
        PlantSimulation(
            reactor=reactor,
            thermal_model=thermal,
            reactor_dynamics=dynamics,
            controller=controller,
            safety_integration=safety,
            telemetry_collector=telemetry,
        )

    assert reactor.state().power_mw == pytest.approx(0.0)
    assert dynamics.state().power_mw == pytest.approx(0.0)
    assert safety.emergency_system.state().active is True
    assert controller.scram_coordinator.scram_confirmed is True
    assert controller.scram_actuator.state().position == pytest.approx(0.0)
    power_readings = [
        reading.value
        for reading in telemetry.readings
        if reading.variable == "reactor_power"
    ]
    assert power_readings == [pytest.approx(0.0)]


def test_failed_telemetry_publication_still_attempts_scram_actuator(
    monkeypatch,
):
    reactor, dynamics, thermal, _ = build_dynamic_plant()
    controller = PlantController(reactor, reactor_dynamics=dynamics)
    collector = TelemetryCollector()
    simulation = PlantSimulation(
        reactor=reactor,
        thermal_model=thermal,
        reactor_dynamics=dynamics,
        controller=controller,
        telemetry_collector=collector,
    )

    def fail_collect(state):
        raise OSError("telemetry unavailable")

    monkeypatch.setattr(collector, "collect", fail_collect)
    with pytest.raises(OSError, match="telemetry unavailable"):
        simulation.scram()

    assert reactor.state().power_mw == pytest.approx(0.0)
    assert dynamics.state().power_mw == pytest.approx(0.0)
    assert simulation.state().power_mw == pytest.approx(0.0)
    assert controller.scram_actuator.state().position == pytest.approx(1.0)


def test_automatic_partial_scram_publishes_unconfirmed_physical_state(
    monkeypatch,
):
    reactor, dynamics, thermal, safety = build_dynamic_plant()
    controller = PlantController(reactor, reactor_dynamics=dynamics)
    telemetry = TelemetryCollector()
    simulation = PlantSimulation(
        reactor=reactor,
        thermal_model=thermal,
        reactor_dynamics=dynamics,
        controller=controller,
        safety_integration=safety,
        telemetry_collector=telemetry,
    )

    def fail_dynamics_scram():
        raise OSError("dynamics rejected SCRAM")

    monkeypatch.setattr(dynamics, "scram", fail_dynamics_scram)
    thermal.temperature_k = 802.0

    with pytest.raises(ScramCoordinatorError, match="ReactorDynamics"):
        simulation.step(dt_s=0.1, heat_removed_mw=0.0)

    assert controller.scram_coordinator.scram_latched is True
    assert controller.scram_coordinator.scram_confirmed is False
    assert reactor.state().power_mw == pytest.approx(0.0)
    assert dynamics.state().power_mw > 0.0
    state = simulation.state()
    assert state.power_mw is None
    assert state.reactor_status == "scram_partial"
    assert state.reactor_power_mw == pytest.approx(0.0)
    assert state.reactor_dynamics_power_mw == pytest.approx(
        dynamics.state().power_mw
    )
    assert state.reactor_scram_confirmed is True
    assert state.reactor_dynamics_scram_confirmed is False
    assert state.scram_complete is False
    assert state.scram_partial is True
    readings = [
        reading
        for reading in telemetry.readings
        if reading.variable == "reactor_power"
    ]
    assert readings == []
    model_power = {
        reading.variable: reading.value
        for reading in telemetry.readings
        if reading.variable in {"reactor_model_power", "reactor_dynamics_power"}
    }
    assert model_power["reactor_model_power"] == pytest.approx(0.0)
    assert model_power["reactor_dynamics_power"] == pytest.approx(
        dynamics.state().power_mw
    )


def test_reactor_scram_failure_keeps_dynamics_power_visible_and_retries(
    monkeypatch,
):
    reactor, dynamics, thermal, safety = build_dynamic_plant()
    controller = PlantController(reactor, reactor_dynamics=dynamics)
    telemetry = TelemetryCollector()
    simulation = PlantSimulation(
        reactor=reactor,
        thermal_model=thermal,
        reactor_dynamics=dynamics,
        controller=controller,
        safety_integration=safety,
        telemetry_collector=telemetry,
    )
    reactor_scram = reactor.scram
    reactor_calls = 0

    def fail_reactor_once():
        nonlocal reactor_calls
        reactor_calls += 1
        if reactor_calls == 1:
            raise OSError("temporary reactor SCRAM failure")
        reactor_scram()

    monkeypatch.setattr(reactor, "scram", fail_reactor_once)
    thermal.temperature_k = 802.0

    with pytest.raises(ScramCoordinatorError, match="Reactor:"):
        simulation.step(dt_s=0.1, heat_removed_mw=0.0)

    partial_state = simulation.state()
    assert controller.scram_coordinator.status == ScramCoordinator.FAILED
    assert controller.scram_coordinator.scram_confirmed is False
    assert partial_state.power_mw is None
    assert partial_state.reactor_status == "scram_partial"
    assert partial_state.reactor_power_mw == pytest.approx(
        reactor.state().power_mw
    )
    assert partial_state.reactor_dynamics_power_mw == pytest.approx(0.0)
    assert partial_state.reactor_scram_confirmed is False
    assert partial_state.reactor_dynamics_scram_confirmed is True
    assert partial_state.scram_partial is True
    assert "temporary reactor SCRAM failure" in partial_state.scram_failure_reason

    readings = telemetry.readings
    assert not [item for item in readings if item.variable == "reactor_power"]
    assert [
        item.value
        for item in readings
        if item.variable == "reactor_model_power"
    ][-1] == pytest.approx(reactor.state().power_mw)
    assert [
        item.value
        for item in readings
        if item.variable == "reactor_dynamics_power"
    ][-1] == pytest.approx(0.0)
    assert [
        item.value for item in readings if item.variable == "scram_complete"
    ][-1] == 0.0
    assert [
        item.value for item in readings if item.variable == "scram_partial"
    ][-1] == 1.0

    state = simulation.step(dt_s=0.1, heat_removed_mw=0.0)
    assert reactor_calls == 2
    assert controller.scram_coordinator.status == ScramCoordinator.COMPLETE
    assert state.scram_complete is True
    assert state.scram_partial is False
    assert state.reactor_status == "shutdown"
    assert state.power_mw == pytest.approx(0.0)
    assert state.reactor_power_mw == pytest.approx(0.0)
    assert state.reactor_dynamics_power_mw == pytest.approx(0.0)
    assert [
        item.value
        for item in telemetry.readings
        if item.variable == "reactor_power"
    ][-1] == pytest.approx(0.0)
    assert [
        (item.status, item.message)
        for item in telemetry.incidents
    ] == [
        ("open", "Reactor: temporary reactor SCRAM failure"),
        ("resolved", "Reactor: temporary reactor SCRAM failure"),
    ]


def test_persistent_reactor_scram_failure_recovers_without_repeating_dynamics(
    monkeypatch,
):
    reactor, dynamics, thermal, safety = build_dynamic_plant()
    controller = PlantController(reactor, reactor_dynamics=dynamics)
    simulation = PlantSimulation(
        reactor=reactor,
        thermal_model=thermal,
        reactor_dynamics=dynamics,
        controller=controller,
        safety_integration=safety,
    )
    reactor_scram = reactor.scram
    dynamics_scram = dynamics.scram
    calls = {"reactor": 0, "dynamics": 0}

    def fail_reactor_twice():
        calls["reactor"] += 1
        if calls["reactor"] <= 2:
            raise OSError("persistent reactor SCRAM failure")
        reactor_scram()

    def count_dynamics_scram():
        calls["dynamics"] += 1
        dynamics_scram()

    monkeypatch.setattr(reactor, "scram", fail_reactor_twice)
    monkeypatch.setattr(dynamics, "scram", count_dynamics_scram)
    thermal.temperature_k = 802.0

    with pytest.raises(ScramCoordinatorError):
        simulation.step(dt_s=0.1, heat_removed_mw=0.0)
    with pytest.raises(ScramCoordinatorError):
        simulation.step(dt_s=0.1, heat_removed_mw=0.0)

    assert simulation.state().scram_partial is True
    assert simulation.state().reactor_power_mw == pytest.approx(
        reactor.state().power_mw
    )
    assert simulation.state().reactor_dynamics_power_mw == pytest.approx(0.0)
    assert calls == {"reactor": 2, "dynamics": 1}

    state = simulation.step(dt_s=0.1, heat_removed_mw=0.0)
    assert state.scram_complete is True
    assert state.power_mw == pytest.approx(0.0)
    assert calls == {"reactor": 3, "dynamics": 1}


@pytest.mark.parametrize("initial_fraction", [0.0, 0.4, 1.0])
def test_injected_instrumentation_starts_at_configured_power(initial_fraction):
    reactor = Reactor(rated_power_mw=100.0)
    reactor.set_power_fraction(initial_fraction)
    dynamics = ReactorDynamics(
        rated_power_mw=100.0,
        initial_power_fraction=initial_fraction,
    )
    instrumentation = PlantInstrumentation()
    controller = PlantController(
        reactor,
        reactor_dynamics=dynamics,
        instrumentation=instrumentation,
    )

    assert controller.power_control.state().position == pytest.approx(
        initial_fraction
    )


def test_injected_instrumentation_preserves_preexisting_scram_position():
    reactor, dynamics, _, _ = build_dynamic_plant()
    coordinator = ScramCoordinator(reactor, dynamics)
    coordinator.scram()
    instrumentation = PlantInstrumentation()
    controller = PlantController(
        reactor,
        reactor_dynamics=dynamics,
        scram_coordinator=coordinator,
        instrumentation=instrumentation,
    )

    assert controller.scram_actuator.state().position == pytest.approx(1.0)
    assert controller.power_control.state().position == pytest.approx(0.0)


def test_reset_scram_rejects_actuator_only_reset_while_latched():
    reactor, dynamics, _, _ = build_dynamic_plant()
    controller = PlantController(reactor, reactor_dynamics=dynamics)
    controller.scram(timestamp_s=1.0)

    with pytest.raises(RuntimeError, match="SCRAM siga enclavado"):
        controller.reset_scram(timestamp_s=2.0)
    assert controller.scram_coordinator.scram_latched is True
    assert controller.scram_actuator.state().position == pytest.approx(1.0)

    controller.reset(timestamp_s=3.0)
    assert controller.reset_scram(timestamp_s=4.0).position == pytest.approx(0.0)


def test_standalone_safety_reset_requires_physical_reset_for_confirmed_scram():
    reactor, dynamics, _, safety = build_dynamic_plant()
    safety.evaluate({"Core Temperature": 802.0}, timestamp_s=1.0)
    coordinator = safety.controller.scram_coordinator

    with pytest.raises(RuntimeError, match="reset físico"):
        safety.reset()

    assert coordinator.scram_latched is True
    assert safety.emergency_system.state().active is True
    assert reactor.state().power_mw == pytest.approx(0.0)
    assert dynamics.state().power_mw == pytest.approx(0.0)
    retained_incident = safety.evaluate(
        {"Core Temperature": 802.0}, timestamp_s=2.0
    ).incidents[0]

    def physical_reset():
        state = dynamics.reset()
        reactor.set_power_fraction(state.power_fraction)

    safety.reset(reset_action=physical_reset)
    assert coordinator.scram_latched is False
    assert safety.emergency_system.state().active is False
    assert reactor.state().power_mw == pytest.approx(100.0)
    assert dynamics.state().power_mw == pytest.approx(100.0)
    assert safety._active_incidents == {}
    assert retained_incident.severity == "critical"


def test_composed_safety_reset_without_coordinator_release_is_owner_only():
    reactor, dynamics, thermal, safety = build_dynamic_plant()
    controller = PlantController(reactor, reactor_dynamics=dynamics)
    PlantSimulation(
        reactor=reactor,
        thermal_model=thermal,
        reactor_dynamics=dynamics,
        controller=controller,
        safety_integration=safety,
    )
    safety.evaluate({"Core Temperature": 802.0})

    with pytest.raises(RuntimeError, match="PlantSimulation.reset"):
        safety.reset(reset_scram_coordinator=False)

    assert controller.scram_coordinator.scram_latched is True
    assert safety.emergency_system.state().active is True
