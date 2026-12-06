from nuclear_sim.plant.simulation import PlantSimulation
from nuclear_sim.database.repository import MySQLRepository
from nuclear_sim.safety.incident import Incident
from .collector import TelemetryCollector
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from nuclear_sim.reactor.materials import ReactorMaterialConfig
    from nuclear_sim.reactor.results import OpenMCResult


def run_openmc(output_directory, config=None):
    """Import OpenMC support only when a caller requests an OpenMC run."""

    from nuclear_sim.reactor.runner import run_openmc as run_openmc_impl

    return run_openmc_impl(output_directory, config=config)

class SimulationRecorder:
    """Ejecuta una simulación y persiste su telemetría en MySQL.

    Cada llamada a ``step`` intenta registrar el snapshot final aunque falle
    una fase de la simulación. La instancia no está protegida por un lock;
    los llamadores deben serializar ``step``, ``start_run`` y ``finish_run``.
    """

    def __init__(
        self,
        simulation: PlantSimulation,
        repository: MySQLRepository,
        collector: TelemetryCollector | None = None,
    ) -> None:
        self.simulation = simulation
        self.repository = repository
        self.collector = collector or TelemetryCollector()
        self.run_id: int | None = None
        self.last_run_id: int | None = None
        self._saved_incidents: set[tuple[str, float, str, str]] = set()
        self._attempted_incidents: set[tuple[str, float, str, str]] = set()
        self._open_incidents: dict[tuple[str, str], Incident] = {}
        
    def start_run(
        self,
        description: str | None = None,
    ) -> int:
        """Crea una nueva ejecución en la base de datos."""

        if self.run_id is not None:
            raise RuntimeError("Ya hay una ejecucion activa.")

        initial_power_mw = self.simulation.state().power_mw
        if initial_power_mw is None:
            raise RuntimeError(
                "No se puede iniciar el registro con un SCRAM incompleto: "
                "la potencia global de la planta no está definida."
            )
        initial_power_fraction = (
            initial_power_mw / self.simulation.reactor.rated_power_mw
        )

        self._saved_incidents.clear()
        self._attempted_incidents.clear()
        self._open_incidents.clear()

        self.run_id = self.repository.create_run(
            initial_power_fraction=initial_power_fraction,
            description=description,
        )

        self.last_run_id = self.run_id
        

        return self.run_id

    def save_openmc_result(
        self,
        result: "OpenMCResult",
    ) -> int:
        """Guarda el resultado OpenMC de la ejecución actual."""

        if self.run_id is None:
            raise RuntimeError(
                "La ejecución no ha sido iniciada. "
                "Llama a start_run() antes de guardar resultados OpenMC."
            )

        return self.repository.save_openmc_result(
            run_id=self.run_id,
            result=result,
        )

    def run_and_save_openmc(
        self,
        output_directory: str | Path,
        material_config: "ReactorMaterialConfig | None" = None,
    ) -> int:
        """Ejecuta OpenMC y guarda su resultado en la ejecución actual."""

        if self.run_id is None:
            raise RuntimeError(
                "La ejecución no ha sido iniciada. "
                "Llama a start_run() antes de ejecutar OpenMC."
            )

        from nuclear_sim.reactor.materials import ReactorMaterialConfig
        from nuclear_sim.reactor.simulation import ReactorSimulationConfig

        if material_config is None:
            material_config = ReactorMaterialConfig()

        simulation_config = ReactorSimulationConfig(
            materials=material_config,
        )

        result = run_openmc(
            output_directory,
            config=simulation_config,
        )

        return self.repository.save_openmc_result(
            run_id=self.run_id,
            result=result,
            fuel_temperature_K=material_config.fuel_temperature,
            moderator_temperature_K=material_config.coolant_temperature,
            u235_enrichment=material_config.enrichment_u235,
        )

    def step(
        self,
        dt_s: float,
        heat_removed_mw: float,
        external_reactivity: float | None = None,
    ):
        """Ejecuta un paso y guarda su telemetría."""

        if self.run_id is None:
            raise RuntimeError(
                "La ejecución no ha sido iniciada. "
                "Llama a start_run() antes de ejecutar pasos."
            )

        state = None
        step_error = None
        step_traceback = None
        try:
            state = self.simulation.step(
                dt_s=dt_s,
                heat_removed_mw=heat_removed_mw,
                external_reactivity=external_reactivity,
            )
        except Exception as error:
            step_error = error
            step_traceback = error.__traceback__

        persistence_errors: list[Exception] = []
        if state is None:
            try:
                state = self.simulation.state()
            except Exception as error:
                persistence_errors.append(error)

        if state is not None:
            try:
                readings = self.collector.collect(state)
            except Exception as error:
                persistence_errors.append(error)
            else:
                try:
                    self.repository.save_readings(
                        run_id=self.run_id,
                        readings=readings,
                    )
                except Exception as error:
                    persistence_errors.append(error)

            incidents = self._incidents_for_state(state, persistence_errors)
            persistence_errors.extend(self._persist_incidents(incidents))

        if step_error is not None:
            if persistence_errors:
                secondary = self._exception_group(
                    "Errores secundarios al registrar el estado final.",
                    persistence_errors,
                )
                raise step_error.with_traceback(step_traceback) from secondary
            raise step_error.with_traceback(step_traceback)

        if persistence_errors:
            raise self._exception_group(
                "No se pudo persistir toda la telemetría del paso.",
                persistence_errors,
            )

        return state

    @staticmethod
    def _exception_group(message: str, errors: list[Exception]) -> Exception:
        if len(errors) == 1:
            return errors[0]
        return ExceptionGroup(message, errors)

    def _incidents_for_state(self, state, errors: list[Exception]) -> list[Incident]:
        incidents: list[Incident] = []
        try:
            safety_state = self.simulation.safety_state
        except Exception as error:
            errors.append(error)
        else:
            if safety_state is not None:
                incidents.extend(safety_state.incidents)

        failure_key = ("SCRAM coordinado incompleto", "critical")
        active_failure = self._open_incidents.get(failure_key)
        failure_reason = getattr(state, "scram_failure_reason", None)
        if failure_reason:
            if active_failure is None:
                incidents.append(
                    Incident(
                        timestamp_s=state.time_s,
                        name=failure_key[0],
                        severity=failure_key[1],
                        message=failure_reason,
                        source="ScramCoordinator",
                        status="open",
                    )
                )
        elif active_failure is not None:
            incidents.append(
                Incident(
                    timestamp_s=state.time_s,
                    name=active_failure.name,
                    severity=active_failure.severity,
                    message=active_failure.message,
                    source=active_failure.source,
                    status="resolved",
                )
            )
        return incidents

    def _persist_incidents(self, incidents: list[Incident]) -> list[Exception]:
        errors: list[Exception] = []
        for incident in incidents:
            incident_key = (
                incident.name,
                incident.timestamp_s,
                incident.severity,
                incident.status,
            )
            if incident.status == "open":
                if incident.severity == "critical":
                    # Preserve the event ordering used for warning escalation.
                    warning_key = (incident.name, "warning")
                    warning = self._open_incidents.get(warning_key)
                    if warning is not None:
                        resolved_warning = Incident(
                            timestamp_s=incident.timestamp_s,
                            name=warning.name,
                            severity=warning.severity,
                            message=warning.message,
                            source=warning.source,
                            status="resolved",
                        )
                        try:
                            self._save_incident_once(resolved_warning)
                        except Exception as error:
                            errors.append(error)
                        self._open_incidents.pop(warning_key, None)

                try:
                    self._save_incident_once(incident)
                except Exception as error:
                    errors.append(error)
                self._open_incidents[(incident.name, incident.severity)] = incident
            else:
                try:
                    self._save_incident_once(incident)
                except Exception as error:
                    errors.append(error)
                self._open_incidents.pop(
                    (incident.name, incident.severity), None
                )

        return errors

    def _save_incident_once(self, incident: Incident) -> None:
        incident_key = (
            incident.name,
            incident.timestamp_s,
            incident.severity,
            incident.status,
        )
        if incident_key in self._attempted_incidents:
            return

        # A repository can raise after a commit with an uncertain outcome.
        # Remember the attempt before calling it so a retry cannot duplicate
        # an event whose first insert may already have succeeded.
        self._attempted_incidents.add(incident_key)
        self.repository.save_incident(run_id=self.run_id, incident=incident)
        self._saved_incidents.add(incident_key)

    def finish_run(
        self,
        status: str = "completed",
    ) -> None:
        """Finaliza la ejecución actual."""

        if self.run_id is None:
            raise RuntimeError(
                "No hay ninguna ejecución activa."
            )

        run_id = self.run_id

        self.repository.finish_run(
            run_id=run_id,
            status=status,
        )

        self.run_id = None

    def run(
        self,
        steps: int,
        dt_s: float,
        heat_removed_mw: float,
        external_reactivity: float | None = None,
    ) -> None:
        """Ejecuta una simulación completa y registra su resultado."""

        self.start_run()

        try:
            for _ in range(steps):
                self.step(
                    dt_s=dt_s,
                    heat_removed_mw=heat_removed_mw,
                    external_reactivity=external_reactivity,
                )

        except Exception:
            self.finish_run(status="failed")
            raise

        else:
            self.finish_run(status="completed")
