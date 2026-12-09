"""Единая логика логических контактов чипа и физических контактов платы.

Два разных домена:

* логический контакт чипа — целый ``0..14`` для MD2, ``1..15`` для OP2 или строка
  ``'AC1'``/``'BC2'`` для общего контакта чипа;
* физический индекс платы — целое ``1..16``.

Перестановка сторон задана ТОЛЬКО здесь, поэтому ручное «Применить» и старт
измерения используют одно и то же преобразование.

MD2: стороны переставлены; ``A(n) -> B(n+1)``, ``B(n) -> A(n+1)``, допустимы ``0..14``.
OP2: стороны переставлены; логический A: ``AC1 -> B1``, ``n -> B(n+1)``;
логический B: ``n -> An``, ``BC2 -> A16``.
Примеры OP2: ``(AC1, 3) -> (3, 1)``, ``(3, BC2) -> (16, 4)``,
``(AC1, BC2) -> (16, 1)``, ``(3, 7) -> (7, 4)``.  ``MD2 (3, 7) -> (8, 4)``.
"""

from __future__ import annotations

CHIP_TYPES = ("MD2", "OP2")
SIDES = ("A", "B")

BOARD_MIN = 1
BOARD_MAX = 16
SPECIAL_BOARD_CONTACT = 16
ORDINARY_MIN = {"MD2": 0, "OP2": 1}
ORDINARY_MAX = {"MD2": 14, "OP2": 15}
SPECIAL_LABELS = {"A": "AC1", "B": "BC2"}


class ContactError(ValueError):
    """Недопустимый логический контакт или пара для выбранного чипа."""


def _check_chip(chip_type) -> str:
    if chip_type not in CHIP_TYPES:
        raise ContactError(f"неизвестный тип чипа: {chip_type!r}")
    return chip_type


def _check_side(side) -> str:
    if side not in SIDES:
        raise ContactError(f"неизвестная сторона контакта: {side!r}")
    return side


def chip_choices(chip_type: str, side: str) -> list:
    """Допустимые логические контакты стороны в порядке показа в GUI."""
    chip_type = _check_chip(chip_type)
    side = _check_side(side)
    values = []
    if chip_type == "OP2" and side == "A":
        values.append(SPECIAL_LABELS[side])
    values.extend(range(ORDINARY_MIN[chip_type], ORDINARY_MAX[chip_type] + 1))
    if chip_type == "OP2" and side == "B":
        values.append(SPECIAL_LABELS[side])
    return values


def is_special(value) -> bool:
    """True для строкового общего контакта ``'AC1'``/``'BC2'``."""
    return isinstance(value, str)


def _range_text(chip_type: str, side: str) -> str:
    if chip_type == "OP2":
        return f"'{SPECIAL_LABELS[side]}' или целые 1..{ORDINARY_MAX[chip_type]}"
    return f"целые {ORDINARY_MIN[chip_type]}..{ORDINARY_MAX[chip_type]}"


def normalize_chip_contact(chip_type: str, side: str, value,
                           *, legacy_16: bool = False):
    """Проверить и нормализовать один логический контакт.

    ``legacy_16`` разрешает читать старое обозначение общего контакта OP2
    целым ``16``: для стороны A оно нормализуется в ``'AC1'``, для B — в
    ``'BC2'``.  Для новых данных используйте ``legacy_16=False``.
    """
    chip_type = _check_chip(chip_type)
    side = _check_side(side)

    if isinstance(value, bool):
        raise ContactError(
            f"{chip_type} {side}: bool не является номером контакта: {value!r}")

    if isinstance(value, int):
        limit = ORDINARY_MAX[chip_type]
        if ORDINARY_MIN[chip_type] <= value <= limit:
            return value
        if chip_type == "OP2" and legacy_16 and value == SPECIAL_BOARD_CONTACT:
            return SPECIAL_LABELS[side]
        raise ContactError(
            f"{chip_type} {side}: {value!r} вне допустимого диапазона "
            f"({_range_text(chip_type, side)})")

    if isinstance(value, str):
        if chip_type == "OP2" and value == SPECIAL_LABELS[side]:
            return value
        raise ContactError(
            f"{chip_type} {side}: недопустимая подпись {value!r}; ожидалось "
            f"{_range_text(chip_type, side)}")

    raise ContactError(
        f"{chip_type} {side}: ожидался целый номер контакта или 'AC1'/'BC2', "
        f"получено {value!r}")


def normalize_pair(chip_type: str, contact_a, contact_b,
                   *, legacy_16: bool = False) -> tuple:
    """Нормализовать и проверить логическую пару (A, B)."""
    a = normalize_chip_contact(chip_type, "A", contact_a, legacy_16=legacy_16)
    b = normalize_chip_contact(chip_type, "B", contact_b, legacy_16=legacy_16)
    return a, b


def _physical(side: str, value) -> int:
    """Физический контакт платы для нормализованного логического контакта."""
    if isinstance(value, str):
        return SPECIAL_BOARD_CONTACT
    return int(value)


def chip_side_to_board_side(chip_type: str, side: str) -> str:
    """Физическая сторона платы для логической стороны чипа.

    У MD2 и OP2 стороны переставлены. Преобразование номеров выполняет
    ``to_board``.
    """
    chip_type = _check_chip(chip_type)
    side = _check_side(side)
    return "B" if side == "A" else "A"


def to_board(chip_type: str, contact_a, contact_b,
             *, legacy_16: bool = True) -> tuple:
    """Перевести логическую пару в физические контакты платы ``(a, b)``.

    Здесь выполняется преобразование номеров и перестановка сторон.
    """
    a = normalize_chip_contact(chip_type, "A", contact_a, legacy_16=legacy_16)
    b = normalize_chip_contact(chip_type, "B", contact_b, legacy_16=legacy_16)
    physical = {"A": _physical("A", a), "B": _physical("B", b)}
    if chip_type == "MD2":
        physical = {"A": a + 1, "B": b + 1}
    else:
        physical["A"] = 1 if a == SPECIAL_LABELS["A"] else a + 1
    return (physical[chip_side_to_board_side(chip_type, "A")],
            physical[chip_side_to_board_side(chip_type, "B")])


def validate_pair(chip_type: str, contact_a, contact_b,
                  *, legacy_16: bool = False) -> tuple:
    """Проверить логическую пару, вернуть нормализованные значения."""
    return normalize_pair(chip_type, contact_a, contact_b, legacy_16=legacy_16)


def format_contact(side: str, value) -> str:
    """Подпись контакта для интерфейса: ``A3``/``B7`` или ``AC1``/``BC2``."""
    _check_side(side)
    if isinstance(value, str):
        return value
    return f"{side}{value}"


def filename_token(side: str, value) -> str:
    """Токен имени файла: ``A03``/``B07`` или ``AC1``/``BC2``."""
    _check_side(side)
    if isinstance(value, str):
        return value
    return f"{side}{value:02d}"


def choice_label(value) -> str:
    """Текст пункта выпадающего списка для логического контакта."""
    return value if isinstance(value, str) else str(value)
