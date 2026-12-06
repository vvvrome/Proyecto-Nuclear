import math
from dataclasses import dataclass
from decimal import Decimal
from numbers import Real


def _is_finite_numeric(value: object) -> bool:
    """Check real numeric finiteness without narrowing large values to float."""

    if not isinstance(value, (Real, Decimal)):
        return False
    if isinstance(value, Decimal):
        return value.is_finite()

    try:
        if math.isfinite(value):
            return True
    except (TypeError, ValueError, OverflowError):
        pass

    # math.isfinite() converts some valid large integers, rationals, and
    # extended-precision real scalars to float. Check IEEE non-finite values
    # directly when that conversion overflows or loses range.
    try:
        return value == value and value != math.inf and value != -math.inf
    except (TypeError, ValueError, OverflowError, ArithmeticError):
        return False


@dataclass(frozen=True)
class SafetyLimit:
    """Límite de seguridad para una variable."""

    name: str
    warning: float
    critical: float

    def __post_init__(self) -> None:
        if not self.name:
            raise ValueError(
                "El nombre del límite no puede estar vacío."
            )

        if not (
            _is_finite_numeric(self.warning)
            and _is_finite_numeric(self.critical)
        ):
            raise ValueError(
                "Los límites de seguridad deben ser finitos y numéricos."
            )

        if self.warning >= self.critical:
            raise ValueError(
                "El límite de warning debe ser menor que el crítico."
            )

    def evaluate(self, value: object) -> str:
        """Clasifica datos finitos; tipos inválidos y no finitos son INVALID."""

        if isinstance(value, bool) or not isinstance(value, (Real, Decimal)):
            return "invalid"

        if not _is_finite_numeric(value):
            return "invalid"

        try:
            if value >= self.critical:
                return "critical"

            if value >= self.warning:
                return "warning"
        except (TypeError, ValueError, OverflowError):
            return "invalid"

        return "normal"
