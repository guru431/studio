import pytest

from tools import public_audits


@pytest.mark.parametrize("path", sorted(public_audits.AUDITS.glob("*.json")), ids=lambda path: path.name)
def test_public_audit_json_uses_placeholders_for_local_projects(path):
    assert public_audits.check_audit(path)


def test_public_audit_cli_reports_malformed_and_unredacted_files(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(public_audits, "AUDITS", tmp_path)
    monkeypatch.setattr("sys.argv", ["public_audits.py"])
    (tmp_path / "partial.json").write_text("{", encoding="utf-8")
    (tmp_path / "valid.json").write_text('{"project": "sample-local"}', encoding="utf-8")
    assert public_audits.main() == 1
    output = capsys.readouterr().out
    assert "partial.json: unreadable audit JSON" in output
    assert "valid.json: local project identities need redaction" in output
