from enum import StrEnum
from typing import Any, ClassVar, cast

from pydantic import BaseModel, ConfigDict

from ecco_obs.fingerprint import Json


class Mark(StrEnum):
    """Whether a spec field changes the numbers (Records) or only the metadata (Exports)."""

    NUMERIC = "numeric"
    DESCRIPTIVE = "descriptive"


NUMERIC: dict[str, Json] = {"mark": Mark.NUMERIC.value}
DESCRIPTIVE: dict[str, Json] = {"mark": Mark.DESCRIPTIVE.value}


class Spec(BaseModel):
    """Base for spec models. Every field must be marked NUMERIC or DESCRIPTIVE.

    The mark decides which fingerprint the field enters (ADR 0001), so an unmarked field is
    refused when the class is defined rather than silently left out of both.
    """

    model_config: ClassVar[ConfigDict] = ConfigDict(frozen=True, extra="forbid")

    @classmethod
    def __pydantic_init_subclass__(cls, **kwargs: Any) -> None:
        super().__pydantic_init_subclass__(**kwargs)
        bad = [name for name in cls.model_fields if _mark(cls, name) is None]
        if bad:
            raise TypeError(f"{cls.__name__}: mark these fields NUMERIC or DESCRIPTIVE: {bad}")


def _mark(cls: type[Spec], name: str) -> Mark | None:
    extra = cls.model_fields[name].json_schema_extra
    value = extra.get("mark") if isinstance(extra, dict) else None
    return Mark(value) if value in tuple(Mark) else None


def marks(cls: type[Spec]) -> dict[str, Mark]:
    """Each field's mark."""
    return {name: cast(Mark, _mark(cls, name)) for name in cls.model_fields}


def _part(spec: Spec, mark: Mark) -> dict[str, Json]:
    names = {name for name, m in marks(type(spec)).items() if m is mark}
    return cast(dict[str, Json], spec.model_dump(mode="json", include=names))


def numeric_part(spec: Spec) -> dict[str, Json]:
    """Return the fields that enter Record fingerprints."""
    return _part(spec, Mark.NUMERIC)


def descriptive_part(spec: Spec) -> dict[str, Json]:
    """Return the fields that enter Export fingerprints."""
    return _part(spec, Mark.DESCRIPTIVE)
