"""Совместимость миграций, включая промежуточные версии и пустую базу."""
from hashlib import sha256

import db


def test_history_through_version_120_matches_published_sql():
    assert list(db.STEPS) == list(range(2, db.VERSION + 1))
    steps = "\0".join(db.STEPS[n] for n in range(2, 121))
    assert sha256(steps.encode()).hexdigest() == "b5c7bd340304c2f5ac43ecde2f09697c029570a448d781e4af083df9919be0e5"


def test_empty_database_uses_published_schema_and_no_legacy_model_backfill():
    base = db.SCHEMA
    for version in range(db.VERSION, 120, -1):
        assert base.endswith(db.STEPS[version])
        base = base.removesuffix(db.STEPS[version])
    assert sha256(base.encode()).hexdigest() == "57a8157a8cd313e499218cfbf37eb947b44a5cde88dc7bd0c71b9eaf514dc6e9"
    assert db.MODEL_OPTIONS_93 in base and db.MODEL_OPTIONS_BACKFILL not in base
    assert db.STEPS[93] == db.MODEL_OPTIONS_93 + db.MODEL_OPTIONS_BACKFILL
