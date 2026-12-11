import pytest

from tools import public_audits


@pytest.mark.parametrize("path", sorted(public_audits.AUDITS.glob("*.json")), ids=lambda path: path.name)
def test_public_audit_json_uses_placeholders_for_local_projects(path):
    assert public_audits.check_audit(path)
