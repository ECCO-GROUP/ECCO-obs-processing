import pytest
from pydantic import Field, ValidationError

from ecco_obs.fingerprint import Fingerprint
from ecco_obs.spec import DESCRIPTIVE, NUMERIC, Mark, Spec, descriptive_part, marks, numeric_part


class Example(Spec):
    scale: float = Field(json_schema_extra=NUMERIC)
    method: str = Field(json_schema_extra=NUMERIC)
    long_name: str = Field(json_schema_extra=DESCRIPTIVE)
    reference: str = Field(default="", json_schema_extra=DESCRIPTIVE)


def example(**changes: object) -> Example:
    values: dict[str, object] = {"scale": 0.5, "method": "nearest", "long_name": "Sea level"}
    return Example.model_validate(values | changes)


def test_an_unmarked_field_is_refused_when_the_class_is_defined() -> None:
    with pytest.raises(TypeError, match=r"Unmarked.*'units'"):

        class Unmarked(Spec):
            scale: float = Field(json_schema_extra=NUMERIC)
            units: str


def test_an_unknown_mark_is_refused() -> None:
    with pytest.raises(TypeError, match="'units'"):

        class Misspelled(Spec):
            units: str = Field(json_schema_extra={"mark": "numerical"})


def test_marks_lists_every_field() -> None:
    assert marks(Example) == {
        "scale": Mark.NUMERIC,
        "method": Mark.NUMERIC,
        "long_name": Mark.DESCRIPTIVE,
        "reference": Mark.DESCRIPTIVE,
    }


def test_projections_split_the_fields() -> None:
    spec = example()
    assert numeric_part(spec) == {"scale": 0.5, "method": "nearest"}
    assert descriptive_part(spec) == {"long_name": "Sea level", "reference": ""}


def test_a_descriptive_change_leaves_the_numeric_part_identical() -> None:
    a, b = example(), example(long_name="Sea surface height anomaly", reference="doi:x")
    assert Fingerprint.of(numeric_part(a)) == Fingerprint.of(numeric_part(b))
    assert Fingerprint.of(descriptive_part(a)) != Fingerprint.of(descriptive_part(b))


def test_a_numeric_change_changes_the_numeric_part() -> None:
    assert numeric_part(example()) != numeric_part(example(scale=0.25))


def test_specs_are_frozen_and_strict_about_unknown_keys() -> None:
    with pytest.raises(ValidationError):
        example(scael=1.0)
    with pytest.raises(ValidationError):
        example().scale = 1.0
