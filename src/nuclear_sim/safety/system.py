from dataclasses import dataclass

from nuclear_sim.safety.limits import SafetyLimit


@dataclass(frozen=True)
class SafetyAssessment:
    """Resultado por variable y estado agregado.

    Precedencia agregada: critical, invalid, warning, normal. Una variable
    inválida no oculta una condición crítica válida.
    """

    overall_status: str
    results: dict[str, str]


class SafetySystem:
    """Gestiona límites y datos inválidos sin convertirlos en mediciones.

    Las claves ausentes y los valores presentes pero inválidos se clasifican
    como ``invalid``; nunca se sustituyen por mediciones ficticias.
    """

    def __init__(self) -> None:
        self._limits: dict[str, SafetyLimit] = {}

    def add_limit(self, limit: SafetyLimit) -> None:
        """Registra un límite de seguridad."""

        if limit.name in self._limits:
            raise ValueError(
                f"Ya existe un límite llamado '{limit.name}'."
            )

        self._limits[limit.name] = limit

    def evaluate(self, values: dict[str, object]) -> SafetyAssessment:
        """Evalúa todas las variables de seguridad."""

        results: dict[str, str] = {}

        for name, limit in self._limits.items():
            if name not in values:
                results[name] = "invalid"
            else:
                results[name] = limit.evaluate(values[name])

        if "critical" in results.values():
            overall_status = "critical"
        elif "invalid" in results.values():
            overall_status = "invalid"
        elif "warning" in results.values():
            overall_status = "warning"
        else:
            overall_status = "normal"

        return SafetyAssessment(
            overall_status=overall_status,
            results=results,
        )

    def limit_count(self) -> int:
        """Devuelve el número de límites registrados."""

        return len(self._limits)
