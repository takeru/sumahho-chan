import json
import math
import operator
import subprocess

import pytest

from q import Registry, cos, expr, hypot, qabs, qmax, qmin, radians, sin, sqrt, tan, val


CLI = "/Applications/SolidCraft.app/Contents/MacOS/solidcraft-cli"


def test_precedence():
    reg = Registry()
    a = reg.param("a", 8, "")
    b = reg.param("b", 3, "")
    c = reg.param("c", 2, "")
    for result, expression, expected in (
        (a - (b - c), "a - (b - c)", 7),
        (a / (b / c), "a / (b / c)", 8 / 1.5),
        ((-a) ** 2, "(-a)^2", 64),
        (2 - a, "2 - a", -6),
        (2 / a, "2 / a", 0.25),
        (-(a + b), "-(a + b)", -11),
        (a * -b, "a * -b", -24),
        (a - b - c, "a - b - c", 3),
        (a + b * c, "a + b * c", 14),
        ((a + b) * c, "(a + b) * c", 22),
        (-(a ** 2), "-a^2", -64),
        (a ** -2, "a^-2", 1 / 64),
        ((a ** b) ** c, "(a^b)^c", 8 ** 6),
        (a ** (b ** c), "a^b^c", 8 ** 9),
        (2 ** b, "2^b", 8),
    ):
        assert expr(result) == expression
        assert val(result) == pytest.approx(expected)
    with pytest.raises(TypeError, match="exponents must be integers"):
        a ** 0.5


@pytest.mark.parametrize("operation", [float, int, bool, round, abs, min, max])
def test_implicit_conversion_fails(operation):
    reg = Registry()
    a = reg.param("a", 1, "")
    with pytest.raises(TypeError):
        operation(a)


@pytest.mark.parametrize("operation", [operator.lt, operator.le, operator.gt, operator.ge, min, max])
def test_implicit_ordering_fails(operation):
    reg = Registry()
    a = reg.param("a", 1, "")
    b = reg.param("b", 1, "")
    with pytest.raises(TypeError):
        operation(a, b)


def test_equality_uses_identity():
    reg = Registry()
    a = reg.param("a", 1, "")
    b = reg.param("b", 1, "")
    assert a == a
    assert a != b
    assert a != 1


@pytest.mark.parametrize(("number", "literal"), [(0.1 + 0.2, "0.3"), (16.0, "16"), (-0.0, "0"), (1e-7, "0.0000001")])
def test_literals(number, literal):
    assert expr(number) == literal


def test_registry():
    reg = Registry()
    top = reg.param("shell_top", 40, "mm", comment="天面")
    zero = reg.param("zero", 0, "")
    one = reg.param("one", 1, "")
    reg.param("mass", 2, "g")
    bottom = reg.define("deck_bottom", top + 1, comment="デッキ下面")
    reg.define("fixed", 16.0)
    assert expr(bottom * one + zero) == "deck_bottom * one + zero"
    assert val(bottom) == 41
    assert reg.commands() == [
        {"command": "parameters.change", "params": params}
        for params in (
            {"name": "shell_top", "expression": "40 mm", "unit": "mm", "comment": "天面"},
            {"name": "zero", "expression": "0", "unit": ""},
            {"name": "one", "expression": "1", "unit": ""},
            {"name": "mass", "expression": "2 g", "unit": "g"},
            {"name": "deck_bottom", "expression": "shell_top + 1", "comment": "デッキ下面"},
            {"name": "fixed", "expression": "16"},
        )
    ]
    with pytest.raises(ValueError, match="Duplicate"):
        reg.define("shell_top", 10)
    with pytest.raises(ValueError, match="Invalid"):
        reg.param("Shell Top", 10, "mm")


def test_angles():
    reg = Registry()
    a = reg.param("a", 30, "deg")
    b = reg.param("b", 10, "deg")
    assert val(a) == pytest.approx(math.pi / 6)
    assert val(sin(a)) == pytest.approx(0.5)
    assert expr(sin(a)) == "sin(a)"
    assert radians(a) is a
    assert sin(radians(30)) == pytest.approx(val(sin(a)))
    assert cos(math.pi) == pytest.approx(-1)
    assert tan(math.pi / 4) == pytest.approx(1)

    angle = reg.define("offset", -(a - b) * 3 / 2)
    assert radians(angle) is angle
    assert expr(angle) == "offset"
    assert val(angle) == pytest.approx(-math.pi / 6)
    assert expr(sin(angle)) == "sin(offset)"
    assert val(a / b) == pytest.approx(3)
    with pytest.raises(TypeError, match="require angle operands"):
        a + 0.1


def evaluated_parameters(**overrides):
    defaults = {
        "neck_ang": (20, "deg"), "neck_half_t": (7.8, "mm"),
        "deck_top": (48, "mm"), "axis_h": (92, "mm"),
        "r_in": (50.4, "mm"), "usb_fb_center": (-19, "mm"), "usb_w": (14, "mm"),
        "r": (50.1, "mm"), "ring_tab": (45, "deg"), "span": (16, "deg"),
    }
    reg = Registry()
    p = {name: reg.param(name, overrides.get(name, value), unit) for name, (value, unit) in defaults.items()}
    z = reg.define("z", p["deck_top"] - p["axis_h"])
    y0 = p["usb_fb_center"] - p["usb_w"] / 2
    y1 = p["usb_fb_center"] + p["usb_w"] / 2
    tab_angle = reg.define("tab_angle", p["ring_tab"] - p["span"] / 2)
    values = {
        "neck_width": reg.define("neck_width", p["neck_half_t"] / cos(p["neck_ang"])),
        "neck_offset": reg.define("neck_offset", z * tan(p["neck_ang"])),
        "shell_cut": reg.define("shell_cut", sqrt(p["r_in"] ** 2 - qmax(qabs(y0), qabs(y1)) ** 2) - 1),
        "tab_x": reg.define("tab_x", p["r"] * cos(radians(p["ring_tab"] - p["span"] / 2))),
        "tab_angle": tab_angle,
        "low_edge": reg.define("low_edge", qmin(y0, y1, 40)),
        "diagonal": reg.define("diagonal", hypot(z, p["neck_half_t"])),
    }
    return reg.commands(), values


@pytest.mark.parametrize(("name", "replacement", "unit"), [
    ("neck_ang", 25, "deg"), ("usb_fb_center", 19, "mm"), ("ring_tab", 135, "deg"),
])
def test_solidcraft_recalculates_expressions(tmp_path, name, replacement, unit):
    commands, initial = evaluated_parameters()
    _, changed = evaluated_parameters(**{name: replacement})
    list_users = {"command": "parameters.list", "params": {"filter": "user"}}
    commands.extend([
        list_users,
        {"command": "parameters.change", "params": {"name": name, "expression": f"{replacement} {unit}"}},
        list_users,
    ])
    script = tmp_path / "formulas.json"
    output = tmp_path / "results.json"
    script.write_text(json.dumps({"commands": commands}), encoding="utf-8")
    result = subprocess.run(
        [CLI, "run", str(script), "--results", "--json-out", str(output), "--quiet"],
        capture_output=True, text=True, check=False,
    )
    assert result.returncode == 0, result.stderr or result.stdout
    rows = json.loads(output.read_text(encoding="utf-8"))

    for snapshot, expected in ((rows[-3], initial), (rows[-1], changed)):
        actual = {p["name"]: p for p in snapshot["parameters"]}
        assert not snapshot["cycles"]
        for param_name, q in expected.items():
            row = actual[param_name]
            assert row["error"] is None
            assert row["unit"] == ("deg" if q.is_angle else "mm")
            expected_value = math.degrees(val(q)) if q.is_angle else val(q)
            assert row["value"] == pytest.approx(expected_value, rel=1e-9, abs=0), param_name
