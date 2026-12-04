"""Carry a Python value and a SolidCraft expression during the CAD migration.

Angle values are radians in Python. Their expressions refer to parameters
with explicit angular units, which SolidCraft handles in its own evaluator.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
import math
import operator
import re


_NEGATION = 3
_POWER = 4
_ATOM = 5
_OPERATORS = {
    "+": (1, operator.add),
    "-": (1, operator.sub),
    "*": (2, operator.mul),
    "/": (2, operator.truediv),
    "^": (_POWER, operator.pow),
}
_NAME = re.compile(r"[a-z][a-z0-9_]*")


@dataclass(frozen=True, eq=False)
class Q:
    value: float
    expression: str
    is_angle: bool = False
    _precedence: int = _ATOM

    def _wrapped(self, minimum: int) -> str:
        if self._precedence < minimum:
            return f"({self.expression})"
        return self.expression

    def _binary(self, other: Q | int | float, symbol: str, *, reflected=False) -> Q:
        other = _operand(other)
        left, right = (other, self) if reflected else (self, other)
        precedence, calculate = _OPERATORS[symbol]
        left_min, right_min = precedence, precedence + 1

        if symbol == "^":
            if right.is_angle or not float(right.value).is_integer():
                raise TypeError("SolidCraft expression exponents must be integers")
            # Power associates to the right and accepts a negated exponent.
            left_min, right_min = _POWER + 1, _NEGATION
            is_angle = left.is_angle and right.value == 1
        elif symbol in ("+", "-"):
            is_angle = _matching_angles(left, right)
        elif symbol == "*":
            is_angle = left.is_angle != right.is_angle
        else:
            is_angle = left.is_angle and not right.is_angle

        separator = "^" if symbol == "^" else f" {symbol} "
        expression = left._wrapped(left_min) + separator + right._wrapped(right_min)
        return Q(calculate(left.value, right.value), expression, is_angle, precedence)

    def __add__(self, other):
        return self._binary(other, "+")

    def __radd__(self, other):
        return self._binary(other, "+", reflected=True)

    def __sub__(self, other):
        return self._binary(other, "-")

    def __rsub__(self, other):
        return self._binary(other, "-", reflected=True)

    def __mul__(self, other):
        return self._binary(other, "*")

    def __rmul__(self, other):
        return self._binary(other, "*", reflected=True)

    def __truediv__(self, other):
        return self._binary(other, "/")

    def __rtruediv__(self, other):
        return self._binary(other, "/", reflected=True)

    def __pow__(self, exponent):
        return self._binary(exponent, "^")

    def __rpow__(self, base):
        return self._binary(base, "^", reflected=True)

    def __neg__(self):
        return Q(-self.value, f"-{self._wrapped(_NEGATION)}", self.is_angle, _NEGATION)

    def __bool__(self):
        raise TypeError("Use val(q) explicitly for truth tests")


def expr(value: Q | int | float) -> str:
    if isinstance(value, Q):
        return value.expression
    if type(value) is int:
        return str(value)
    if type(value) is float:
        if not math.isfinite(value):
            raise ValueError("SolidCraft literals must be finite")
        if value == 0:
            return "0"
        # Drop float arithmetic noise and spell out small values in decimal.
        return format(Decimal(format(value, ".15g")), "f")
    raise TypeError("Expected a Q, int, or float")


def val(value: Q | int | float) -> float:
    if isinstance(value, Q):
        return value.value
    if type(value) in (int, float):
        return float(value)
    raise TypeError("Expected a Q, int, or float")


def _operand(value: Q | int | float) -> Q:
    if isinstance(value, Q):
        return value
    expression = expr(value)
    precedence = _NEGATION if expression.startswith("-") else _ATOM
    return Q(val(value), expression, _precedence=precedence)


def _matching_angles(first: Q, *others: Q) -> bool:
    if any(first.is_angle != other.is_angle for other in others):
        raise TypeError("Angle addition, subtraction and limits require angle operands")
    return first.is_angle


def _function(function, *operands: Q | int | float, is_angle=False) -> Q:
    arguments = ", ".join(expr(operand) for operand in operands)
    result = function(*(val(operand) for operand in operands))
    return Q(result, f"{function.__name__}({arguments})", is_angle)


def radians(value: Q | int | float) -> Q | float:
    if isinstance(value, Q):
        if not value.is_angle:
            raise TypeError("radians(q) requires an angular Q")
        return value
    return math.radians(val(value))


def _trig(function, angle: Q | int | float) -> Q | float:
    if isinstance(angle, Q):
        return _function(function, radians(angle))
    return function(val(angle))


def sin(angle):
    return _trig(math.sin, angle)


def cos(angle):
    return _trig(math.cos, angle)


def tan(angle):
    return _trig(math.tan, angle)


def sqrt(value):
    return _function(math.sqrt, value)


def hypot(a, b):
    return _function(math.hypot, a, b)


def qmin(a, b, *others):
    operands = tuple(_operand(value) for value in (a, b, *others))
    return _function(min, *operands, is_angle=_matching_angles(*operands))


def qmax(a, b, *others):
    operands = tuple(_operand(value) for value in (a, b, *others))
    return _function(max, *operands, is_angle=_matching_angles(*operands))


def qabs(value):
    operand = _operand(value)
    return _function(abs, operand, is_angle=operand.is_angle)


class Registry:
    def __init__(self):
        self._parameters = {}

    def _register(self, name, operand, comment, **extra):
        if not _NAME.fullmatch(name):
            raise ValueError(f"Invalid parameter name: {name!r}")
        if name in self._parameters:
            raise ValueError(f"Duplicate parameter name: {name!r}")
        params = dict(name=name, expression=operand.expression, **extra)
        if comment is not None:
            params["comment"] = comment
        self._parameters[name] = params
        return Q(operand.value, name, operand.is_angle)

    def param(self, name: str, value: int | float, unit: str, comment: str | None = None) -> Q:
        numeric = val(value)
        if unit == "deg":
            numeric = math.radians(numeric)
        expression = f"{value} {unit}" if unit else str(value)
        return self._register(name, Q(numeric, expression, unit in ("deg", "rad")), comment, unit=unit)

    def define(self, name: str, q_or_number: Q | int | float, comment: str | None = None) -> Q:
        return self._register(name, _operand(q_or_number), comment)

    def commands(self) -> list[dict]:
        return [{"command": "parameters.change", "params": params.copy()} for params in self._parameters.values()]
