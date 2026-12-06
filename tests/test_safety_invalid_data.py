import math
from decimal import Decimal

import pytest

from nuclear_sim.plant.reactor import Reactor
from nuclear_sim.plant.safety_integration import SafetyIntegration
from nuclear_sim.safety.limits import SafetyLimit
from nuclear_sim.safety.system import SafetySystem


def build_integration() -> tuple[Reactor, SafetyIntegration]:
    reactor = Reactor(rated_power_mw=100.0)
    reactor.set_power_fraction(0.4)
    safety_system = SafetySystem()
    safety_system.add_limit(
        SafetyLimit(name="Temperature", warning=100.0, critical=200.0)
    )
    safety_system.add_limit(
        SafetyLimit(name="Pressure", warning=10.0, critical=20.0)
    )
    return reactor, SafetyIntegration(reactor, safety_system)


@pytest.mark.parametrize(
    "value",
    [
        math.nan,
        math.inf,
        -math.inf,
        Decimal("NaN"),
        Decimal("Infinity"),
        Decimal("-Infinity"),
        None,
        "100",
        True,
    ],
)
def test_safety_limit_classifies_non_numeric_and_non_finite_values_invalid(
    value,
):
    limit = SafetyLimit(name="Temperature", warning=100.0, critical=200.0)

    assert limit.evaluate(value) == "invalid"


@pytest.mark.parametrize(
    ("value", "expected"),
    [(0, "normal"), (100, "warning"), (200, "critical")],
)
def test_safety_limit_accepts_finite_integer_measurements(value, expected):
    limit = SafetyLimit(name="Temperature", warning=100.0, critical=200.0)

    assert limit.evaluate(value) == expected


@pytest.mark.parametrize("value", [10**400, Decimal("1e10000")])
def test_safety_limit_accepts_large_but_finite_numeric_measurements(value):
    limit = SafetyLimit(name="Temperature", warning=100.0, critical=200.0)

    assert limit.evaluate(value) == "critical"


def test_safety_limit_rejects_non_finite_thresholds():
    with pytest.raises(ValueError, match="deben ser finitos"):
        SafetyLimit(name="Temperature", warning=100.0, critical=math.inf)


def test_invalid_measurement_creates_alarm_and_incident_without_scram():
    reactor, integration = build_integration()

    state = integration.evaluate(
        {"Temperature": math.nan, "Pressure": 5.0},
        timestamp_s=1.0,
    )

    assert state.assessment.overall_status == "invalid"
    assert state.assessment.results == {
        "Temperature": "invalid",
        "Pressure": "normal",
    }
    assert [(alarm.name, alarm.severity) for alarm in state.alarms] == [
        ("Temperature", "invalid")
    ]
    assert [(incident.name, incident.severity) for incident in state.incidents] == [
        ("Temperature", "invalid")
    ]
    assert state.emergency_active is False
    assert integration.controller.scram_coordinator.scram_latched is False
    assert reactor.state().power_mw == pytest.approx(40.0)


def test_persistent_invalid_measurement_reuses_single_incident():
    _, integration = build_integration()
    values = {"Temperature": math.inf, "Pressure": 5.0}

    first = integration.evaluate(values, timestamp_s=1.0)
    second = integration.evaluate(values, timestamp_s=2.0)

    assert len(first.incidents) == 1
    assert len(second.incidents) == 1
    assert second.incidents[0] == first.incidents[0]


def test_invalid_measurement_recovers_and_resolves_invalid_incident():
    _, integration = build_integration()
    integration.evaluate(
        {"Temperature": None, "Pressure": 5.0},
        timestamp_s=1.0,
    )

    recovered = integration.evaluate(
        {"Temperature": 50.0, "Pressure": 5.0},
        timestamp_s=2.0,
    )

    assert recovered.assessment.overall_status == "normal"
    assert len(recovered.incidents) == 1
    assert recovered.incidents[0].severity == "invalid"
    assert recovered.incidents[0].status == "resolved"
    assert recovered.alarms == ()


def test_invalid_reading_preserves_then_resolves_prior_warning_incident():
    _, integration = build_integration()
    integration.evaluate(
        {"Temperature": 150.0, "Pressure": 5.0},
        timestamp_s=1.0,
    )

    invalid = integration.evaluate(
        {"Temperature": math.nan, "Pressure": 5.0},
        timestamp_s=2.0,
    )
    recovered = integration.evaluate(
        {"Temperature": 50.0, "Pressure": 5.0},
        timestamp_s=3.0,
    )

    assert {(item.severity, item.status) for item in invalid.incidents} == {
        ("warning", "open"),
        ("invalid", "open"),
    }
    assert {(item.severity, item.status) for item in recovered.incidents} == {
        ("warning", "resolved"),
        ("invalid", "resolved"),
    }


def test_invalid_and_warning_are_reported_without_scram():
    reactor, integration = build_integration()

    state = integration.evaluate(
        {"Temperature": "bad", "Pressure": 15.0},
    )

    assert state.assessment.overall_status == "invalid"
    assert state.assessment.results == {
        "Temperature": "invalid",
        "Pressure": "warning",
    }
    assert {(alarm.name, alarm.severity) for alarm in state.alarms} == {
        ("Temperature", "invalid"),
        ("Pressure", "warning"),
    }
    assert state.emergency_active is False
    assert integration.controller.scram_coordinator.scram_latched is False
    assert reactor.state().power_mw == pytest.approx(40.0)


def test_valid_critical_keeps_scram_priority_when_another_value_is_invalid():
    reactor, integration = build_integration()

    state = integration.evaluate(
        {"Temperature": math.nan, "Pressure": 25.0},
        timestamp_s=1.0,
    )

    assert state.assessment.overall_status == "critical"
    assert state.assessment.results == {
        "Temperature": "invalid",
        "Pressure": "critical",
    }
    assert {(alarm.name, alarm.severity) for alarm in state.alarms} == {
        ("Temperature", "invalid"),
        ("Pressure", "critical"),
    }
    assert {(incident.name, incident.severity) for incident in state.incidents} == {
        ("Temperature", "invalid"),
        ("Pressure", "critical"),
    }
    assert state.emergency_active is True
    assert reactor.state().power_mw == pytest.approx(0.0)


def test_same_measurement_invalid_then_critical_resolves_distinct_incidents():
    _, integration = build_integration()
    integration.evaluate(
        {"Temperature": math.nan, "Pressure": 5.0},
        timestamp_s=1.0,
    )

    critical = integration.evaluate(
        {"Temperature": 250.0, "Pressure": 5.0},
        timestamp_s=2.0,
    )

    assert {
        (incident.severity, incident.status) for incident in critical.incidents
    } == {
        ("invalid", "resolved"),
        ("critical", "open"),
    }
    assert critical.assessment.overall_status == "critical"


def test_missing_safety_variable_is_invalid_without_scram():
    reactor, integration = build_integration()

    state = integration.evaluate({"Temperature": 50.0})

    assert state.assessment.overall_status == "invalid"
    assert state.assessment.results == {
        "Temperature": "normal",
        "Pressure": "invalid",
    }
    assert [(alarm.name, alarm.severity) for alarm in state.alarms] == [
        ("Pressure", "invalid")
    ]
    assert state.emergency_active is False
    assert reactor.state().power_mw == pytest.approx(40.0)
    assert integration.controller.scram_coordinator.scram_latched is False


def test_missing_value_does_not_hide_a_valid_critical_condition():
    reactor, integration = build_integration()

    state = integration.evaluate({"Temperature": 250.0})

    assert state.assessment.overall_status == "critical"
    assert state.assessment.results == {
        "Temperature": "critical",
        "Pressure": "invalid",
    }
    assert state.emergency_active is True
    assert reactor.state().power_mw == pytest.approx(0.0)


def test_multiple_invalid_measurements_recover_independently():
    reactor, integration = build_integration()

    invalid = integration.evaluate(
        {"Temperature": math.nan, "Pressure": None},
        timestamp_s=1.0,
    )
    partial_recovery = integration.evaluate(
        {"Temperature": 50.0, "Pressure": "bad"},
        timestamp_s=2.0,
    )
    full_recovery = integration.evaluate(
        {"Temperature": 50.0, "Pressure": 5.0},
        timestamp_s=3.0,
    )

    assert invalid.assessment.overall_status == "invalid"
    assert invalid.assessment.results == {
        "Temperature": "invalid",
        "Pressure": "invalid",
    }
    assert {(alarm.name, alarm.severity) for alarm in invalid.alarms} == {
        ("Temperature", "invalid"),
        ("Pressure", "invalid"),
    }
    assert {(incident.name, incident.severity, incident.status)
            for incident in invalid.incidents} == {
        ("Temperature", "invalid", "open"),
        ("Pressure", "invalid", "open"),
    }
    assert partial_recovery.assessment.overall_status == "invalid"
    assert {(incident.name, incident.severity, incident.status)
            for incident in partial_recovery.incidents} == {
        ("Temperature", "invalid", "resolved"),
        ("Pressure", "invalid", "open"),
    }
    assert full_recovery.assessment.overall_status == "normal"
    assert {(incident.name, incident.severity, incident.status)
            for incident in full_recovery.incidents} == {
        ("Pressure", "invalid", "resolved"),
    }
    assert integration.controller.scram_coordinator.scram_latched is False
    assert reactor.state().power_mw == pytest.approx(40.0)
