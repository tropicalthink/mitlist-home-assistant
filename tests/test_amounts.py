"""Amounts in what people write."""

from __future__ import annotations

import pytest

from custom_components.mitlist.amounts import read_amount, read_line, write_amount


@pytest.mark.parametrize(
    ("text", "line"),
    [
        ("milk", ("milk", 1, "")),
        ("2 l milk", ("milk", 2, "l")),
        ("1.5kg potatoes", ("potatoes", 1.5, "kg")),
        ("1,5 l Milch", ("Milch", 1.5, "l")),
        ("milk 2 l", ("milk", 2, "l")),
        ("Milch (500 ml)", ("Milch", 500, "ml")),
        ("3 lemons", ("lemons", 3, "")),
        ("two bottles of wine", ("wine", 2, "bottles")),
        ("500 g de tomates", ("tomates", 500, "g")),
        ("1 litre d'huile", ("huile", 1, "litre")),
        ("½ kg Mehl", ("Mehl", 0.5, "kg")),
        ("1 ½ kg flour", ("flour", 1.5, "kg")),
        ("1 1/2 kg flour", ("flour", 1.5, "kg")),
        ("6 x 1.5 l water", ("water", 6, "× 1.5 l")),
        ("3x yoghurt", ("yoghurt", 3, "")),
        ("3 x yoghurt", ("yoghurt", 3, "")),
        ("eggs x 6", ("eggs", 6, "")),
        # Names that look like amounts.
        ("7up", ("7up", 1, "")),
        ("3.5% milk", ("3.5% milk", 1, "")),
        ("4711 cologne", ("4711 cologne", 1, "")),
        ("2 kg", ("2 kg", 1, "")),
        ("3/2 pizza", ("3/2 pizza", 1, "")),
        ("two brothers", ("two brothers", 1, "")),
    ],
)
def test_a_line(text: str, line: tuple[str, float, str]) -> None:
    """How much of what."""
    assert tuple(read_line(text)) == line


@pytest.mark.parametrize(
    ("text", "amount"),
    [
        ("2 l", (2, "l")),
        ("3", (3, "")),
        ("6 × 1.5 l", (6, "× 1.5 l")),
        ("6 x 1.5 l water", None),
        ("2 people", None),
        ("the blue one", None),
        ("0", None),
    ],
)
def test_an_amount(text: str, amount: tuple[float, str] | None) -> None:
    """An amount and nothing else."""
    assert read_amount(text) == amount


@pytest.mark.parametrize(
    ("quantity", "unit", "comma", "text"),
    [
        (1, "", False, ""),
        (1, "l", False, "1 l"),
        (1.5, "kg", True, "1,5 kg"),
        (0.3333, "", False, "0.33"),
        (10, "", False, "10"),
        (6, "× 1.5 l", False, "6 × 1.5 l"),
    ],
)
def test_writing(quantity: float, unit: str, comma: bool, text: str) -> None:
    """As a person would write it."""
    assert write_amount(quantity, unit, comma) == text
