from nuclear_sim.telemetry.models import TelemetryReading
from nuclear_sim.telemetry.collector import TelemetryCollector
from nuclear_sim.plant.simulation import PlantState
from nuclear_sim.plant.simulation import PlantSimulation
from nuclear_sim.thermal.thermal_model import ThermalModel
from nuclear_sim.plant.simulation import Reactor
from nuclear_sim.plant.reactor_dynamics import ReactorDynamics
from nuclear_sim.plant.plant_controller import PlantController
from nuclear_sim.telemetry.simulation_recorder import SimulationRecorder
from nuclear_sim.telemetry.history import HistoricalService
from nuclear_sim.safety.incident import Incident
from nuclear_sim.safety.system import SafetySystem
from nuclear_sim.safety.system import SafetyLimit
from nuclear_sim.plant.safety_integration import SafetyIntegration
from nuclear_sim.thermal.power_cycle import PowerCycle
from nuclear_sim.thermal.coolant import Coolant
from nuclear_sim.thermal.heat_transfer import HeatTransferModel
from nuclear_sim.thermal.steam_generator import SteamGenerator
from nuclear_sim.thermal.turbine import Turbine
from nuclear_sim.thermal.generator import Generator
import pytest

def create_power_cycle():
    return PowerCycle(
        coolant=Coolant(
            mass_flow_kg_s=1000.0,
            inlet_temperature_k=573.15,
            pressure_mpa=15.5,
        ),
        heat_transfer=HeatTransferModel(),
        steam_generator=SteamGenerator(),
        turbine=Turbine(),
        generator=Generator(),
    )

class FailingSimulation:
    def __init__(self):
        self._state = None
        self.reactor = Reactor(rated_power_mw=3000)

    def state(self):
        return self.reactor.state()

    def step(
        self,
        dt_s,
        heat_removed_mw,
        external_reactivity=None,
    ):
        raise RuntimeError("Fallo simulado")
    

def test_telemetry_reading_creation():
    reading = TelemetryReading(
        timestamp_s=10.5,
        variable="reactor_power",
        value=2400.0,
        unit="MW",
    )

    assert reading.timestamp_s == 10.5
    assert reading.variable == "reactor_power"
    assert reading.value == 2400.0
    assert reading.unit == "MW"


def test_telemetry_reading_is_immutable():
    reading = TelemetryReading(
        timestamp_s=10.5,
        variable="reactor_power",
        value=2400.0,
        unit="MW",
    )

    try:
        reading.value = 2500.0
        assert False, "TelemetryReading debería ser inmutable"
    except AttributeError:
        pass

def test_telemetry_collector_collects_plant_state():
    state = PlantState(
        time_s=10.0,
        power_mw=2400.0,
        temperature_k=600.0,
        reactor_status="running",
        electrical_power_mw=900.0,
        auxiliary_power_mw=50.0,
        net_electrical_power_mw=850.0,
    )

    collector = TelemetryCollector()

    readings = collector.collect(state)

    assert len(readings) == 22
    assert all(reading.timestamp_s == 10.0 for reading in readings)


def test_telemetry_collector_contains_reactor_power():
    state = PlantState(
        time_s=5.0,
        power_mw=2400.0,
        temperature_k=600.0,
        reactor_status="running",
        electrical_power_mw=900.0,
        auxiliary_power_mw=50.0,
        net_electrical_power_mw=850.0,
    )

    collector = TelemetryCollector()

    readings = collector.collect(state)

    reactor_power = next(
        reading
        for reading in readings
        if reading.variable == "reactor_power"
    )

    assert reactor_power.value == 2400.0
    assert reactor_power.unit == "MW"

def test_simulation_generates_telemetry():
    reactor = Reactor(rated_power_mw=3000)
    telemetry = TelemetryCollector()

    simulation = PlantSimulation(
        reactor=reactor,
        thermal_model=ThermalModel(),
        telemetry_collector=telemetry,
    )

    state = simulation.step(
        dt_s=0.1,
        heat_removed_mw=0.0,
    )

    readings = telemetry.collect(state)

    assert len(readings) == 22
    assert all(isinstance(reading, TelemetryReading) for reading in readings)

class FakeRepository:
    def __init__(self):
        self.created_runs = []
        self.saved_readings = []
        self.saved_incidents= []
        self.finished_runs = []

    def create_run(
        self,
        initial_power_fraction,
        description=None,
    ):
        self.created_runs.append(
            {
                "initial_power_fraction": initial_power_fraction,
                "description": description,
            }
        )

        return 123

    def save_readings(self, run_id, readings):
        self.saved_readings.append(
            {
                "run_id": run_id,
                "readings": readings,
            }
        )

    def save_incident(self, run_id, incident):
        self.saved_incidents.append(
            {
                "run_id": run_id,
                "incident": incident,
            }
        )

    def finish_run(self, run_id, status="completed"):
        self.finished_runs.append(
            {
                "run_id": run_id,
                "status": status,
            }
        )


def create_recordable_scram_simulation(telemetry_collector=None):
    reactor = Reactor(rated_power_mw=100.0)
    reactor.set_power_fraction(1.0)
    thermal = ThermalModel(
        initial_temperature_k=799.0,
        thermal_capacity_mj_per_k=1.0,
    )
    dynamics = ReactorDynamics(
        rated_power_mw=100.0,
        thermal_model=thermal,
    )
    safety_system = SafetySystem()
    safety_system.add_limit(
        SafetyLimit(name="Core Temperature", warning=800.0, critical=801.0)
    )
    safety = SafetyIntegration(
        reactor=reactor,
        safety_system=safety_system,
        reactor_dynamics=dynamics,
    )
    controller = PlantController(reactor, reactor_dynamics=dynamics)
    simulation = PlantSimulation(
        reactor=reactor,
        thermal_model=thermal,
        reactor_dynamics=dynamics,
        controller=controller,
        safety_integration=safety,
        telemetry_collector=telemetry_collector,
    )
    return reactor, dynamics, thermal, controller, simulation


def test_simulation_recorder_creates_run():
    reactor = Reactor(rated_power_mw=3000)

    simulation = PlantSimulation(
        reactor=reactor,
        thermal_model=ThermalModel(),
    )

    repository = FakeRepository()

    recorder = SimulationRecorder(
        simulation=simulation,
        repository=repository,
    )

    run_id = recorder.start_run(
        description="Prueba de recorder",
    )

    assert run_id == 123
    assert len(repository.created_runs) == 1
    assert repository.created_runs[0]["description"] == (
        "Prueba de recorder"
    )


def test_simulation_recorder_saves_telemetry():
    reactor = Reactor(rated_power_mw=3000)

    simulation = PlantSimulation(
        reactor=reactor,
        thermal_model=ThermalModel(),
    )

    repository = FakeRepository()

    recorder = SimulationRecorder(
        simulation=simulation,
        repository=repository,
    )

    recorder.start_run()

    state = recorder.step(
        dt_s=0.1,
        heat_removed_mw=0.0,
    )

    assert state.time_s == 0.1
    assert len(repository.saved_readings) == 1
    assert repository.saved_readings[0]["run_id"] == 123
    assert len(repository.saved_readings[0]["readings"]) == 22


def test_simulation_recorder_finishes_run():
    reactor = Reactor(rated_power_mw=3000)

    simulation = PlantSimulation(
        reactor=reactor,
        thermal_model=ThermalModel(),
    )

    repository = FakeRepository()

    recorder = SimulationRecorder(
        simulation=simulation,
        repository=repository,
    )

    recorder.start_run()

    recorder.finish_run()

    assert len(repository.finished_runs) == 1
    assert repository.finished_runs[0]["run_id"] == 123
    assert repository.finished_runs[0]["status"] == "completed"

def test_simulation_recorder_marks_failed_run():
    reactor = Reactor(rated_power_mw=3000)

    simulation = PlantSimulation(
        reactor=reactor,
        thermal_model=ThermalModel(),
    )

    repository = FakeRepository()

    recorder = SimulationRecorder(
        simulation=simulation,
        repository=repository,
    )

    recorder.start_run()

    recorder.finish_run(status="failed")

    assert len(repository.finished_runs) == 1
    assert repository.finished_runs[0]["run_id"] == 123
    assert repository.finished_runs[0]["status"] == "failed"


def test_simulation_recorder_requires_active_run():
    reactor = Reactor(rated_power_mw=3000)

    simulation = PlantSimulation(
        reactor=reactor,
        thermal_model=ThermalModel(),
    )

    repository = FakeRepository()

    recorder = SimulationRecorder(
        simulation=simulation,
        repository=repository,
    )

    with pytest.raises(RuntimeError):
        recorder.step(
            dt_s=0.1,
            heat_removed_mw=0.0,
        )

def test_simulation_recorder_runs_complete_simulation():
    reactor = Reactor(rated_power_mw=3000)

    simulation = PlantSimulation(
        reactor=reactor,
        thermal_model=ThermalModel(),
    )

    repository = FakeRepository()

    recorder = SimulationRecorder(
        simulation=simulation,
        repository=repository,
    )

    recorder.run(
        steps=3,
        dt_s=0.1,
        heat_removed_mw=0.0,
    )

    assert len(repository.created_runs) == 1
    assert len(repository.saved_readings) == 3
    assert len(repository.finished_runs) == 1

    assert repository.finished_runs[0]["status"] == "completed"


def test_simulation_recorder_marks_run_failed_on_error():
    simulation = FailingSimulation()
    repository = FakeRepository()

    recorder = SimulationRecorder(
        simulation=simulation,
        repository=repository,
    )

    with pytest.raises(RuntimeError, match="Fallo simulado"):
        recorder.run(
            steps=3,
            dt_s=0.1,
            heat_removed_mw=0.0,
        )

    assert len(repository.created_runs) == 1
    assert len(repository.finished_runs) == 1

    assert repository.finished_runs[0]["status"] == "failed"

class FakeHistoryRepository:
    def __init__(self):
        self.runs = [
            {
                "id": 1,
                "started_at": "2026-10-24 10:00:00",
                "ended_at": "2026-10-24 10:05:00",
                "description": "Simulación nominal",
                "initial_power_fraction": 0.8,
                "status": "completed",
            },
            {
                "id": 2,
                "started_at": "2026-10-24 11:00:00",
                "ended_at": None,
                "description": "Simulación en curso",
                "initial_power_fraction": 0.5,
                "status": "running",
            },
        ]

        self.readings = {
            1: [
                TelemetryReading(
                    timestamp_s=0.1,
                    variable="reactor_power",
                    value=2400.0,
                    unit="MW",
                ),
                TelemetryReading(
                    timestamp_s=0.2,
                    variable="reactor_power",
                    value=2410.0,
                    unit="MW",
                ),
            ]
        }
        self.incidents = {
            1: [
                Incident(
                    timestamp_s=1.5,
                    name="Core Temperature",
                    severity="warning",
                    message="Temperatura del núcleo elevada.",
                    source="SafetyIntegration",
                    status="open",
                )
            ]
        }

    def get_runs(self):
        return self.runs

    def get_readings(self, run_id, variable=None):
        readings = self.readings.get(run_id, [])

        if variable is None:
            return readings

        return [
            reading
            for reading in readings
            if reading.variable == variable
        ]

    def get_incidents(self, run_id):
        return self.incidents.get(run_id, [])
    
def test_historical_service_returns_runs():
    repository = FakeHistoryRepository()

    service = HistoricalService(repository)

    runs = service.get_runs()

    assert len(runs) == 2
    assert runs[0]["id"] == 1
    assert runs[0]["status"] == "completed"


def test_historical_service_returns_variable_history():
    repository = FakeHistoryRepository()

    service = HistoricalService(repository)

    readings = service.get_variable_history(
        run_id=1,
        variable="reactor_power",
    )

    assert len(readings) == 2
    assert readings[0].value == pytest.approx(2400.0)
    assert readings[1].value == pytest.approx(2410.0)


def test_historical_service_returns_empty_history_for_unknown_run():
    repository = FakeHistoryRepository()

    service = HistoricalService(repository)

    readings = service.get_variable_history(
        run_id=999,
        variable="reactor_power",
    )

    assert readings == []

def test_simulation_recorder_finish_clears_active_run():
    reactor = Reactor(rated_power_mw=3000)

    simulation = PlantSimulation(
        reactor=reactor,
        thermal_model=ThermalModel(),
    )

    repository = FakeRepository()

    recorder = SimulationRecorder(
        simulation=simulation,
        repository=repository,
    )

    recorder.start_run()
    recorder.finish_run()

    assert recorder.run_id is None

def test_simulation_recorder_rejects_second_active_run():
    reactor = Reactor(rated_power_mw=3000)

    simulation = PlantSimulation(
        reactor=reactor,
        thermal_model=ThermalModel(),
    )

    repository = FakeRepository()

    recorder = SimulationRecorder(
        simulation=simulation,
        repository=repository,
    )

    recorder.start_run()

    with pytest.raises(RuntimeError):
        recorder.start_run()

def test_historical_service_returns_incidents():
    repository = FakeHistoryRepository()

    service = HistoricalService(repository)

    incidents = service.get_incidents(
        run_id=1,
    )

    assert len(incidents) == 1

    incident = incidents[0]

    assert incident.timestamp_s == pytest.approx(1.5)
    assert incident.name == "Core Temperature"
    assert incident.severity == "warning"
    assert incident.message == "Temperatura del núcleo elevada."
    assert incident.source == "SafetyIntegration"
    assert incident.status == "open"

def test_simulation_recorder_persists_incident():
    reactor = Reactor(rated_power_mw=3000)
    thermal_model = ThermalModel()
    power_cycle = create_power_cycle()

    safety = SafetySystem()

    safety.add_limit(
        SafetyLimit(
            name="Primary Pressure",
            warning=15.0,
            critical=16.0,
        )
    )

    safety_integration = SafetyIntegration(
        reactor=reactor,
        safety_system=safety,
    )

    simulation = PlantSimulation(
        reactor=reactor,
        thermal_model=thermal_model,
        power_cycle=power_cycle,
        safety_integration=safety_integration,
    )

    repository = FakeRepository()

    recorder = SimulationRecorder(
        simulation=simulation,
        repository=repository,
    )

    recorder.start_run()

    recorder.step(
        dt_s=1.0,
        heat_removed_mw=0.0,
    )

    assert len(repository.saved_incidents) == 1

    saved = repository.saved_incidents[0]

    assert saved["run_id"] == 123
    assert saved["incident"].name == "Primary Pressure"
    assert saved["incident"].severity == "warning"
    assert saved["incident"].status == "open"


def test_simulation_recorder_persists_warning_escalation_and_recovery():
    reactor = Reactor(rated_power_mw=100.0)
    reactor.set_power_fraction(0.4)
    power_cycle = create_power_cycle()
    power_cycle.coolant.pressure_mpa = 15.5
    safety = SafetySystem()
    safety.add_limit(
        SafetyLimit(name="Primary Pressure", warning=15.0, critical=16.0)
    )
    integration = SafetyIntegration(reactor, safety)
    simulation = PlantSimulation(
        reactor=reactor,
        thermal_model=ThermalModel(),
        power_cycle=power_cycle,
        safety_integration=integration,
    )
    repository = FakeRepository()
    recorder = SimulationRecorder(simulation, repository)
    recorder.start_run()

    recorder.step(dt_s=0.1, heat_removed_mw=0.0)
    power_cycle.coolant.pressure_mpa = 16.5
    recorder.step(dt_s=0.1, heat_removed_mw=0.0)
    recorder.step(dt_s=0.1, heat_removed_mw=0.0)
    power_cycle.coolant.pressure_mpa = 14.0
    recorder.step(dt_s=0.1, heat_removed_mw=0.0)

    saved = [entry["incident"] for entry in repository.saved_incidents]
    assert [(item.severity, item.status) for item in saved] == [
        ("warning", "open"),
        ("warning", "resolved"),
        ("critical", "open"),
        ("critical", "resolved"),
    ]
    assert saved[0].timestamp_s == pytest.approx(0.0)
    assert saved[1].timestamp_s == pytest.approx(0.2)
    assert saved[2].timestamp_s == pytest.approx(0.0)
    assert saved[3].timestamp_s == pytest.approx(0.4)


def test_simulation_recorder_keeps_distinct_same_time_incidents():
    reactor = Reactor(rated_power_mw=100.0)
    safety = SafetySystem()
    safety.add_limit(
        SafetyLimit(name="Core Temperature", warning=700.0, critical=900.0)
    )
    safety.add_limit(
        SafetyLimit(name="Primary Pressure", warning=15.0, critical=16.0)
    )
    power_cycle = create_power_cycle()
    power_cycle.coolant.pressure_mpa = 15.5
    integration = SafetyIntegration(reactor, safety)
    simulation = PlantSimulation(
        reactor=reactor,
        thermal_model=ThermalModel(initial_temperature_k=800.0),
        power_cycle=power_cycle,
        safety_integration=integration,
    )
    repository = FakeRepository()
    recorder = SimulationRecorder(simulation, repository)
    recorder.start_run()
    recorder.step(dt_s=0.0, heat_removed_mw=0.0)

    saved = [entry["incident"] for entry in repository.saved_incidents]
    assert {(item.name, item.timestamp_s, item.severity, item.status)
            for item in saved} == {
        ("Core Temperature", 0.0, "warning", "open"),
        ("Primary Pressure", 0.0, "warning", "open"),
    }


def test_recorder_persists_final_scram_state_when_actuator_fails(monkeypatch):
    reactor, dynamics, thermal, controller, simulation = (
        create_recordable_scram_simulation()
    )
    repository = FakeRepository()
    recorder = SimulationRecorder(simulation, repository)
    recorder.start_run()
    thermal.temperature_k = 802.0

    def fail_actuator(*, position, timestamp_s):
        raise OSError("actuator unavailable")

    monkeypatch.setattr(controller.scram_actuator, "set_position", fail_actuator)

    with pytest.raises(OSError, match="actuator unavailable"):
        recorder.step(dt_s=0.1, heat_removed_mw=0.0)

    assert reactor.state().power_mw == pytest.approx(0.0)
    assert dynamics.state().power_mw == pytest.approx(0.0)
    assert len(repository.saved_readings) == 1
    readings = repository.saved_readings[0]["readings"]
    assert next(item.value for item in readings if item.variable == "reactor_power") == pytest.approx(0.0)
    assert next(item.value for item in readings if item.variable == "scram_complete") == 1.0
    assert any(item.severity == "critical" for item in [
        entry["incident"] for entry in repository.saved_incidents
    ])


def test_recorder_persists_state_when_simulation_telemetry_fails(monkeypatch):
    class FailingTelemetry:
        def collect(self, state):
            raise OSError("simulation telemetry unavailable")

    _, dynamics, thermal, _, simulation = create_recordable_scram_simulation(
        telemetry_collector=FailingTelemetry()
    )
    repository = FakeRepository()
    recorder = SimulationRecorder(simulation, repository)
    recorder.start_run()
    thermal.temperature_k = 802.0

    with pytest.raises(OSError, match="simulation telemetry unavailable"):
        recorder.step(dt_s=0.1, heat_removed_mw=0.0)

    assert dynamics.state().power_mw == pytest.approx(0.0)
    assert len(repository.saved_readings) == 1
    readings = repository.saved_readings[0]["readings"]
    assert next(item.value for item in readings if item.variable == "reactor_power") == pytest.approx(0.0)


def test_recorder_persists_partial_scram_powers_and_failure_incident(
    monkeypatch,
):
    reactor, dynamics, thermal, _, simulation = create_recordable_scram_simulation()
    repository = FakeRepository()
    recorder = SimulationRecorder(simulation, repository)
    recorder.start_run()
    thermal.temperature_k = 802.0
    reactor_scram = reactor.scram

    def fail_reactor_scram():
        raise OSError("reactor rejected SCRAM")

    monkeypatch.setattr(reactor, "scram", fail_reactor_scram)
    with pytest.raises(RuntimeError, match="SCRAM.*incompleto"):
        recorder.step(dt_s=0.1, heat_removed_mw=0.0)

    assert simulation.state().power_mw is None
    assert simulation.state().reactor_power_mw > 0.0
    assert simulation.state().reactor_dynamics_power_mw == pytest.approx(0.0)
    readings = repository.saved_readings[-1]["readings"]
    variables = {item.variable: item.value for item in readings}
    assert "reactor_power" not in variables
    assert variables["reactor_model_power"] == pytest.approx(
        reactor.state().power_mw
    )
    assert variables["reactor_dynamics_power"] == pytest.approx(0.0)
    assert variables["reactor_scram_confirmed"] == 0.0
    assert variables["reactor_dynamics_scram_confirmed"] == 1.0
    assert variables["scram_partial"] == 1.0
    failure_events = [
        entry["incident"]
        for entry in repository.saved_incidents
        if entry["incident"].name == "SCRAM coordinado incompleto"
    ]
    assert len(failure_events) == 1
    assert failure_events[0].status == "open"
    assert "reactor rejected SCRAM" in failure_events[0].message

    monkeypatch.setattr(reactor, "scram", reactor_scram)
    state = recorder.step(dt_s=0.1, heat_removed_mw=0.0)
    assert state.scram_complete is True
    failure_events = [
        entry["incident"]
        for entry in repository.saved_incidents
        if entry["incident"].name == "SCRAM coordinado incompleto"
    ]
    assert [event.status for event in failure_events] == ["open", "resolved"]


def test_recorder_propagates_persistence_failure_without_claiming_success():
    class FailingRepository(FakeRepository):
        def save_readings(self, run_id, readings):
            raise OSError("database unavailable")

    _, _, _, _, simulation = create_recordable_scram_simulation()
    repository = FailingRepository()
    recorder = SimulationRecorder(simulation, repository)
    recorder.start_run()

    with pytest.raises(OSError, match="database unavailable"):
        recorder.step(dt_s=0.1, heat_removed_mw=0.0)

    assert repository.saved_readings == []


def test_recorder_preserves_step_and_persistence_errors_together(monkeypatch):
    class FailingRepository(FakeRepository):
        def save_readings(self, run_id, readings):
            raise RuntimeError("database write failed")

    _, _, thermal, controller, simulation = create_recordable_scram_simulation()
    repository = FailingRepository()
    recorder = SimulationRecorder(simulation, repository)
    recorder.start_run()
    thermal.temperature_k = 802.0

    def fail_actuator(*, position, timestamp_s):
        raise OSError("primary actuator failure")

    monkeypatch.setattr(controller.scram_actuator, "set_position", fail_actuator)

    with pytest.raises(OSError, match="primary actuator failure") as raised:
        recorder.step(dt_s=0.1, heat_removed_mw=0.0)

    assert isinstance(raised.value.__cause__, RuntimeError)
    assert "database write failed" in str(raised.value.__cause__)
    assert len(repository.saved_incidents) >= 1


def test_recorder_deduplicates_incident_after_late_failure_retry(monkeypatch):
    _, _, thermal, controller, simulation = create_recordable_scram_simulation()
    repository = FakeRepository()
    recorder = SimulationRecorder(simulation, repository)
    recorder.start_run()
    thermal.temperature_k = 802.0
    original_set_position = controller.scram_actuator.set_position
    attempts = 0

    def fail_actuator_once(*, position, timestamp_s):
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise OSError("temporary actuator failure")
        return original_set_position(position=position, timestamp_s=timestamp_s)

    monkeypatch.setattr(
        controller.scram_actuator,
        "set_position",
        fail_actuator_once,
    )

    with pytest.raises(OSError, match="temporary actuator failure"):
        recorder.step(dt_s=0.1, heat_removed_mw=0.0)
    recorder.step(dt_s=0.1, heat_removed_mw=0.0)

    critical_incidents = [
        entry["incident"]
        for entry in repository.saved_incidents
        if entry["incident"].severity == "critical"
        and entry["incident"].name == "Core Temperature"
    ]
    assert len(critical_incidents) == 1


def test_recorder_does_not_duplicate_incident_after_ambiguous_persist_error():
    class CommitThenFailRepository(FakeRepository):
        failures_left = 1

        def save_incident(self, run_id, incident):
            super().save_incident(run_id, incident)
            if self.failures_left:
                self.failures_left -= 1
                raise OSError("connection lost after insert")

    _, _, thermal, _, simulation = create_recordable_scram_simulation()
    repository = CommitThenFailRepository()
    recorder = SimulationRecorder(simulation, repository)
    recorder.start_run()
    thermal.temperature_k = 802.0

    with pytest.raises(OSError, match="connection lost after insert"):
        recorder.step(dt_s=0.1, heat_removed_mw=0.0)
    recorder.step(dt_s=0.1, heat_removed_mw=0.0)

    critical_incidents = [
        entry["incident"]
        for entry in repository.saved_incidents
        if entry["incident"].name == "Core Temperature"
        and entry["incident"].status == "open"
    ]
    assert len(critical_incidents) == 1
