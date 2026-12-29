"""Сверка CSV, JSON с повтором ключа, ввода для расчёта и поправок."""
import csv
import json

from studio_native import core


class Duplicate(ValueError):
    pass


def strict(module):
    def parser(line, field, n=1):
        return json.loads(line, parse_float=str, object_pairs_hook=lambda pairs: module.unique_pairs(pairs, field, n, Duplicate))
    return parser


def outcome(fn, *args):
    try:
        return fn(*args)
    except (ValueError, csv.Error) as err:
        return type(err), str(err)


def test_native_reviews_and_duplicate_field_number(golden):
    for text in ("", "a,b\nX\n", "a,b\nX,Y,Z", "a,a\nX,Y", "c\n\nA\rB\r\nC", "\nx,y\nX,Y",
                 'x,y\r\na,"quoted\r\nline"\r\n\r\nb,"😀""!"', 'a,b\nx,"broken', 'a,a\n"broken',
                 '{"x":1.010,"y":"A"}\n\n{"x":3.10,"x":"B"}', ' \n{"a": 2, "b": 1.10}\r{"a": "x"}',
                 '{"xx":[]}', 'n\tgroup\r1\tX\r2\tY'):
        golden.check("review_records", outcome(core.review_records, text, "Вход", strict(core), csv.field_size_limit()))


def test_native_compute_decimal_values_with_old_line_endings(golden):
    for text in ("", "n\n", "n\r1\r2", "n\r\n0.12\n-1.11\n", "n\n\n1\n\n2", "n,n\n4,2", 'n\n"1', "n\tid\n1\ta\n2\tb",
                 'n,id\n2,"x\ny"\n3,"q""s"', "\nn\n1.2", "n\n1.2\nnot a number", 'n\n,\n"'):
        args = (text, "\t" if "\t" in text else ",", "n", [], {}, None, csv.field_size_limit())
        golden.check("chat_subtotal", outcome(core.chat_subtotal, *args))


def test_audit_corrections_and_model_group_differences(golden):
    rows = [{"id": "1", "group": "X", "n": "2.01"}, {"id": "2", "group": "Y", "n": "1.90"}]
    for key in ("id", "", "group", "absent"):
        for updates in ([], [{"id": "3"}], [{"id": "1", "n": "4"}]):
            for response in ("", '{"X": 1}', '{"X":"NaN"}', '{"X":1, "X":2}'):
                args = (rows, updates, key, "n", "group", {}, response)
                golden.check("review_table", outcome(core.review_table, *args, strict(core)))
