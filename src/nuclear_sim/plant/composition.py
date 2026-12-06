"""Helpers for keeping a composed plant's object graph stable."""


class PlantCompositionBound:
    """Reject reference changes after an object joins a PlantSimulation.

    Concrete components declare their composition-defining attributes in
    ``_composition_fields``. Mutable model state remains untouched.
    """

    _composition_fields: frozenset[str] = frozenset()

    def __setattr__(self, name: str, value: object) -> None:
        if name not in self._composition_fields:
            object.__setattr__(self, name, value)
            return

        lock = getattr(self, "_lock", None)
        if lock is None:
            lock = getattr(self, "_operation_lock", None)
        if lock is None:
            self._set_composition_field(name, value)
            return

        # Serialize direct assignment with graph binding and supported setters.
        # Component locks are reentrant, so existing setters can keep their
        # own critical sections.
        with lock:
            self._set_composition_field(name, value)

    def _set_composition_field(self, name: str, value: object) -> None:
        owner = getattr(self, "_plant_composition_owner", None)
        if owner is not None:
            try:
                current = object.__getattribute__(self, name)
            except AttributeError:
                current = _UNSET
            if current is not value:
                raise RuntimeError(
                    f"No se puede cambiar {name} después de componer "
                    f"{type(self).__name__} en PlantSimulation."
                )
        object.__setattr__(self, name, value)

    def _bind_to_plant(self, owner: object) -> None:
        lock = getattr(self, "_lock", None)
        if lock is None:
            lock = getattr(self, "_operation_lock", None)

        if lock is None:
            self._set_composition_owner(owner)
            return

        with lock:
            self._set_composition_owner(owner)

    def _set_composition_owner(self, owner: object) -> None:
        current_owner = getattr(self, "_plant_composition_owner", None)
        if current_owner is not None and current_owner is not owner:
            raise RuntimeError(
                f"{type(self).__name__} ya pertenece a otra PlantSimulation."
            )
        object.__setattr__(self, "_plant_composition_owner", owner)

    def _ensure_composition_mutable(self) -> None:
        if getattr(self, "_plant_composition_owner", None) is not None:
            raise RuntimeError(
                f"No se puede reconfigurar {type(self).__name__} después "
                "de componerlo en PlantSimulation."
            )


_UNSET = object()
