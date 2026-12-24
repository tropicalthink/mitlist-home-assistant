"""Amounts of list lines: "2 l milk", the way the app's add line reads it.

A small part of the app's parser: figures, fractions and the usual units in the
app's five languages. What it does not know stays part of the name.
"""

from __future__ import annotations

import re
from typing import NamedTuple

# The units the app knows (list_composer_parser.dart).
_UNITS = """
    g gr gram grams gramm gramme grammes gramo gramos kg kilo kilos kilogram kilograms
    kilogramme kilogrammes kilogramm mg pfund lb lbs oz pound pounds ounce ounces l liter
    liters litre litres litro litros ltr ml cl dl milliliter milliliters millilitre
    millilitres gallon gallons pint pints quart quarts can cans tin tins pack packs packet
    packets bottle bottles box boxes bag bags jar jars bunch bunches piece pieces pc pcs
    carton cartons loaf loaves head heads stick sticks tub tubs roll rolls dozen dozens tube
    tubes crate crates case cases punnet punnets stück stk st dose dosen pck pkg pckg
    packung packungen flasche flaschen fl bund glas gläser becher beutel tüte tüten päckchen
    kasten kästen netz rolle rollen dutzend würfel schale schalen kiste kisten laib sack
    tuben riegel kopf köpfe stange stangen tafel tafeln boîte boîtes paquet paquets
    bouteille bouteilles sachet sachets botte bottes pièce pièces brique briques douzaine
    douzaines boite boites filets tablette tablettes canette canettes pot pots barquette
    barquettes lata latas paquete paquetes botella botellas bolsa bolsas caja cajas bote
    botes ud uds unidad unidades barra barras tarro tarros malla mallas manojo manojos
    docena docenas cartón cartones blik blikken pak pakken pakje pakjes fles flessen stuk
    stuks zak zakken zakje zakjes doos bos bossen krat kratten potten rol bosje bosjes
    blikje blikjes flesje flesjes dash dashes handful handfuls handvoll schuss poignée
    poignées brin brins branche branches feuille feuilles unité unités puñado puñados hoja
    hojas scheutje scheutjes handje handvol blaadje blaadjes blatt blätter btl pk msp
    mililitro mililitros kilogramo kilogramos cup cups tbsp tsp tablespoon tablespoons
    teaspoon teaspoons pinch clove cloves slice slices el tl esslöffel teelöffel tasse
    tassen prise zehe zehen scheibe scheiben gousse gousses tranche tranches pincée pincées
    cuillère cuillères cs cc cda cdas cdta cdtas cucharada cucharadas cucharadita
    cucharaditas diente dientes pizca taza tazas rebanada rebanadas eetlepel eetlepels
    theelepel theelepels teen tenen teentje takje takjes snuf teentjes snufje plak plakken
    kopje kopjes
"""
UNITS = frozenset(_UNITS.split())

NUMBERS = {
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8,
    "nine": 9, "ten": 10, "twelve": 12, "a": 1, "an": 1, "half": 0.5,
    "ein": 1, "eine": 1, "einen": 1, "zwei": 2, "drei": 3, "vier": 4, "fünf": 5, "sechs": 6,
    "sieben": 7, "acht": 8, "neun": 9, "zehn": 10, "zwölf": 12, "halber": 0.5, "halbes": 0.5,
    "un": 1, "une": 1, "deux": 2, "trois": 3, "quatre": 4, "cinq": 5, "sept": 7, "huit": 8,
    "neuf": 9, "dix": 10, "douze": 12, "demi": 0.5,
    "una": 1, "dos": 2, "tres": 3, "cuatro": 4, "cinco": 5, "seis": 6, "siete": 7, "ocho": 8,
    "nueve": 9, "diez": 10, "doce": 12, "medio": 0.5,
    "een": 1, "twee": 2, "drie": 3, "vijf": 5, "zes": 6, "zeven": 7, "negen": 9, "tien": 10,
    "twaalf": 12,
}  # fmt: skip
FRACTIONS = {
    "¼": 1 / 4, "½": 1 / 2, "¾": 3 / 4, "⅓": 1 / 3, "⅔": 2 / 3,
    "⅛": 1 / 8, "⅜": 3 / 8, "⅝": 5 / 8, "⅞": 7 / 8,
}  # fmt: skip

_NUMBER = r"\d+ \d/\d|\d/\d|\d* ?[¼½¾⅓⅔⅛⅜⅝⅞]|\d+(?:[.,]\d+)?"
_SIZE = r"\d+(?:[.,]\d+)?\s*(?:kg|mg|ml|cl|dl|oz|lbs?|gr|g|l|liters?|litres?|litros?)"
# Names that begin with a number.
_NAME = re.compile(
    r"7 ?up|(?:5|five)[ -]spice|\d+ (?:in|en) \d+ .*|\d{4,} .*"
    r"|(?:\d+|three|four|five|drei|vier|trois|quatre)[ -]"
    r"(?:cheese|käse|kaas|grain|korn|granen|minute|minuten)[ -].+",
    re.IGNORECASE,
)
_PACKS = re.compile(rf"(\d+)\s*[x×*]\s*({_SIZE})(?:\s+(.+))?", re.IGNORECASE)
_TIMES = re.compile(rf"({_NUMBER})\s*[x×]\s+(.+)", re.IGNORECASE)
_BEFORE = re.compile(rf"({_NUMBER})\s*(.+)")
_AFTER = re.compile(rf"(.+?)[\s(]+({_NUMBER})\s*([^\d\s.,()]+)\.?\)?")
_TIMES_AFTER = re.compile(r"(.+?)[\s(]+[x×]\s*(\d+)\)?", re.IGNORECASE)
_CONNECTOR = re.compile(r"(?:(?:of|de la|del|de|van|von)\s+|d['’])(?=\S)", re.IGNORECASE)


class Line(NamedTuple):
    """What a line says: how much of what."""

    name: str
    quantity: float = 1
    unit: str = ""


def read_line(text: str) -> Line:
    """Read "2 l milk", "milk 2 l", "3 lemons" or "two bottles of wine"."""
    text = " ".join(text.split())
    if _NAME.fullmatch(text):
        return Line(text)
    if (pack := _PACKS.fullmatch(text)) and pack[3]:
        return Line(_thing(pack[3]), float(pack[1]), f"× {pack[2]}")
    if times := _TIMES.fullmatch(text):
        return Line(times[2], _number(times[1]) or 1)
    if (before := _BEFORE.fullmatch(text)) and (quantity := _number(before[1])):
        unit, _, name = before[2].partition(" ")
        if name and _is_unit(unit):
            return Line(_thing(name), quantity, unit)
        # "3.5% milk" and "2nd hand" are names; "3 lemons" is three.
        if text[before.end(1)].isspace() and not _is_unit(before[2]):
            return Line(before[2], quantity)
        return Line(text)
    first, _, rest = text.partition(" ")
    unit, _, name = rest.partition(" ")
    if name and first.lower() in NUMBERS and _is_unit(unit):
        return Line(_thing(name), NUMBERS[first.lower()], unit)
    if (after := _AFTER.fullmatch(text)) and _is_unit(after[3]) and (n := _number(after[2])):
        return Line(after[1], n, after[3])
    if after := _TIMES_AFTER.fullmatch(text):
        return Line(after[1], float(after[2]))
    return Line(text)


def read_amount(text: str) -> tuple[float, str] | None:
    """Read an amount and nothing else: "2 l", "3", "6 × 1.5 l"."""
    text = " ".join(text.split())
    if pack := _PACKS.fullmatch(text):
        return None if pack[3] else (float(pack[1]), f"× {pack[2]}")
    if match := re.fullmatch(rf"({_NUMBER})\s*(\S*)", text):
        quantity = _number(match[1])
        if quantity and (not match[2] or _is_unit(match[2])):
            return quantity, match[2]
    return None


def write_amount(quantity: float, unit: str, comma: bool = False) -> str:
    """Write an amount as a person would; nothing for one of a thing."""
    if quantity == 1 and not unit:
        return ""
    figure = f"{quantity:.2f}".rstrip("0").rstrip(".")
    if comma:
        figure = figure.replace(".", ",")
    return f"{figure} {unit}".strip()


def _is_unit(word: str) -> bool:
    return word.lower().rstrip(".") in UNITS


def _thing(name: str) -> str:
    """Drop the word that joins a unit to its thing: "of milk"."""
    return _CONNECTOR.sub("", name, count=1) if _CONNECTOR.match(name) else name


def _number(text: str) -> float | None:
    """Read a figure; None when it is nothing or no amount ("3/2", "0")."""
    text = text.strip()
    if text[-1] in FRACTIONS:
        return float(text[:-1].strip() or 0) + FRACTIONS[text[-1]]
    whole, _, part = text.rpartition(" ")
    if "/" in part:
        over, under = part.split("/")
        if under not in ("2", "3", "4", "8") or over >= under:
            return None
        return float(whole or 0) + int(over) / int(under)
    return float(text.replace(",", ".")) or None
