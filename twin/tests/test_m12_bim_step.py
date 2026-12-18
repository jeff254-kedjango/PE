"""M12 — BIM / IFC ingestion: the ISO 10303-21 reader (twin/bim/step.py). Pure; inputs are SYNTHETIC text."""
from __future__ import annotations

import pytest

from PE.twin.bim import step
from PE.twin.bim.step import DERIVED, Enum, Ref, StepError, Typed

from . import m12_bim_fixtures as F

HEADER = ("ISO-10303-21;\nHEADER;\nFILE_DESCRIPTION(('SYNTHETIC TEST FIXTURE'),'2;1');\n"
          "FILE_NAME('x.ifc','2026-01-01T00:00:00',('a'),('o'),'p','s','');\nFILE_SCHEMA(('IFC4'));\nENDSEC;\n")


def doc(data: str, tail: str = "ENDSEC;\nEND-ISO-10303-21;\n") -> str:
    return HEADER + "DATA;\n" + data + "\n" + tail


def one(body: str):
    return step.parse(doc(f"#1={body};")).entities[1]


def fails(text: str, code: str = "bim.parse_error", **kw) -> StepError:
    with pytest.raises(StepError) as exc:
        step.parse(text, **kw)
    assert exc.value.code == code, exc.value.message
    assert "line" in exc.value.message or code == "bim.not_step" or "HEADER" in exc.value.message
    return exc.value


def test_header_and_entities_are_read():
    f = step.parse(doc("#1=IFCWALL('g',$,*,#2,.T.);\n#2 = IFCDIRECTION ( ( 0. , 1. ) ) ;"))
    assert f.header["FILE_SCHEMA"] == [["IFC4"]]
    assert f.header["FILE_DESCRIPTION"] == [["SYNTHETIC TEST FIXTURE"], "2;1"]
    assert f.header["FILE_NAME"][5] == "s"
    e = f.entities[1]
    assert (e.id, e.type) == (1, "IFCWALL")
    assert e.args == ["g", None, DERIVED, Ref(2), Enum("T")]
    assert isinstance(e.args[4], Enum) and not isinstance(e.args[0], Enum)
    assert f.entities[2].args == [[0.0, 1.0]]


def test_numbers_integers_reals_exponents_and_signs():
    e = one("X(1,-2,+3,0.,1.5,-2.5E+3,1.E-5,6.02e23,007)")
    assert e.args == [1, -2, 3, 0.0, 1.5, -2500.0, 1e-5, 6.02e23, 7]
    assert [type(v) for v in e.args] == [int, int, int, float, float, float, float, float, int]


def test_strings_quotes_and_control_directives():
    e = one(r"X('it''s','','a\\b','\X2\20140041\X0\','\X\E9','\S\i','\X4\0001F600\X0\','\PA\x','semi;colon)(,')")
    assert e.args == ["it's", "", "a\\b", "—A", "é", "é", "\U0001F600", "x", "semi;colon)(,"]


def test_malformed_control_directives_pass_through_as_text():
    e = one(r"X('\X2\12\X0\','\X2\ZZZZ\X0\','\X2\0041','\Q\','tail\')")
    assert e.args == [r"\X2\12\X0" + "\\", r"\X2\ZZZZ\X0" + "\\", r"\X2\0041", "\\Q\\", "tail\\"]


def test_nested_lists_typed_values_and_empty_lists():
    e = one("X((1,(2,(3,()))),IFCLENGTHMEASURE(1.),IFCBOOLEAN(.T.),(IFCLINEINDEX((1,2)),IFCARCINDEX((2,3,4))),())")
    assert e.args[0] == [1, [2, [3, []]]]
    assert isinstance(e.args[1], Typed) and e.args[1].type == "IFCLENGTHMEASURE" and e.args[1].value == 1.0
    assert e.args[2].value == "T" and isinstance(e.args[2].value, Enum)
    assert [t.type for t in e.args[3]] == ["IFCLINEINDEX", "IFCARCINDEX"] and e.args[3][1].value == [2, 3, 4]
    assert e.args[4] == []


def test_comments_whitespace_and_case():
    text = doc("/* a */ #1 /* b */ = /* c */ ifcWall /* d */ ( /* e */ 'x' /* f */ , /* ; ' ( */ .t. ) /* g */ ;\n"
               "/* multi\nline\n*/\n#2=X\n(\n1\n,\n2\n)\n;")
    f = step.parse(text)
    assert f.entities[1].type == "IFCWALL" and f.entities[1].args == ["x", Enum("T")]
    assert f.entities[2].args == [1, 2]
    # a comment between the last ENDSEC and the end marker
    assert step.parse(doc("#1=X();", "ENDSEC;\n/* bye */\nEND-ISO-10303-21;\n\n")).entities[1].args == []


def test_complex_instances_are_kept_but_not_interpreted():
    f = step.parse(doc("#1=(IFCA(1)IFCB('x',#2));\n#2=X();"))
    e = f.entities[1]
    assert e.type == "(COMPLEX)" and [p.type for p in e.args] == ["IFCA", "IFCB"]
    assert list(step.iter_refs(e.args)) == [Ref(2)]


def test_iter_refs_finds_references_at_any_depth():
    e = one("X(#5,(#6,(#7,IFCY(#8))),'#9',$)")
    assert sorted(r.id for r in step.iter_refs(e.args)) == [5, 6, 7, 8]


@pytest.mark.parametrize("data", [
    "#1=X('unterminated);",
    "#1=X(1,);",
    "#1=X(,1);",
    "#1=X(1 2);",
    "#1=X(1;",
    "#1=X(1));",
    "#1=X(1)",
    "#1 X(1);",
    "#1=X(\"0AF\");",
    "#1=X(1); /* never closed",
    "#1=X(1);\n#1=X(2);",
    "1=X(1);",
    "#1=X(@);",
    "#1=(IFCA(1)2);",
    "#1=X(1.2.3);",
])
def test_syntax_errors_are_parse_errors_with_a_line(data):
    fails(doc(data))


def test_structure_errors():
    assert fails("hello", "bim.not_step")
    fails(doc("#1=X();", "ENDSEC;\n"))                                    # no end marker (truncated)
    fails(doc("#1=X();", "ENDSEC;\nEND-ISO-10303-21;\ntrailing"))          # content after the end
    fails(doc("#1=X();", "ENDSEC;\nDATA;\n#2=X();\nENDSEC;\nEND-ISO-10303-21;\n"))   # a second DATA section
    fails(HEADER.replace("FILE_SCHEMA(('IFC4'));\n", "") + "DATA;\nENDSEC;\nEND-ISO-10303-21;\n")
    fails(HEADER.replace("FILE_SCHEMA(('IFC4'));", "FILE_SCHEMA(('IFC4'));FILE_SCHEMA(('IFC4'));")
          + "DATA;\nENDSEC;\nEND-ISO-10303-21;\n")
    fails("ISO-10303-21;\nDATA;\nENDSEC;\nEND-ISO-10303-21;\n")           # no HEADER section


def test_limits_entities_depth_and_string_length():
    many = "\n".join(f"#{i}=X();" for i in range(1, 8))
    assert len(step.parse(doc(many), max_entities=7).entities) == 7
    fails(doc(many), "bim.limits_exceeded", max_entities=6)
    nested = "#1=X(" + "(" * 40 + ")" * 40 + ");"
    fails(doc(nested), "bim.limits_exceeded")
    assert step.parse(doc(nested), max_depth=64).entities[1].args != []
    typed = "#1=X(" + "IFCY(" * 40 + ")" * 40 + ");"
    fails(doc(typed), "bim.limits_exceeded")
    fails(doc("#1=X('" + "a" * 101 + "');"), "bim.limits_exceeded", max_string=100)
    assert step.parse(doc("#1=X('" + "a" * 100 + "');"), max_string=100).entities[1].args == ["a" * 100]


def test_deep_nesting_does_not_recurse():
    """No recursion bomb: nesting far beyond Python's recursion limit is read (when the limit allows) or refused by
    the limit — never a RecursionError."""
    depth = 50_000
    text = doc("#1=X(" + "(" * depth + ")" * depth + ");")
    fails(text, "bim.limits_exceeded")
    value = step.parse(text, max_depth=depth + 10).entities[1].args[0]
    n = 0
    while value:
        value, n = value[0], n + 1
    assert n == depth - 1
    assert list(step.iter_refs(step.parse(text, max_depth=depth + 10).entities[1].args)) == []


def test_the_fixture_is_valid_step_and_labelled_synthetic():
    for data in (F.synthetic_ifc4(), F.synthetic_ifc2x3()):
        f = step.parse(data.decode("ascii"))
        assert F.SYNTHETIC_NOTE in f.header["FILE_DESCRIPTION"][0][1]
        assert F.SYNTHETIC_NOTE in f.header["FILE_NAME"][5]
        assert f.header["FILE_NAME"][2] == [F.AUTHOR_MARKER]
        assert len(f.entities) > 150
        assert all(r.id in f.entities for e in f.entities.values() for r in step.iter_refs(e.args))
