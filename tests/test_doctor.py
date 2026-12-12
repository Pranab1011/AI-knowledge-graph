import json

from conftest import make_settings

from ai_knowledge_graph.connectors import registry
from ai_knowledge_graph.connectors.base import Connector, Setting
from ai_knowledge_graph.doctor import Doctor


def by_name(doctor, section):
    return {c.name: c for c in doctor.checks if c.section == section}


def test_nothing_configured_says_what_is_missing_and_never_imports_disabled(monkeypatch):
    monkeypatch.setitem(registry.BUILTIN, "broken", "tests_missing_module.nowhere:Broken")
    doctor = Doctor(make_settings(), offline=True).run()
    settings = by_name(doctor, "settings")
    assert settings["database"].status == "fail" and "DATABASE_URL" in settings["database"].detail
    assert settings["profile"].status == "ok"
    connectors = by_name(doctor, "connectors")
    assert connectors["dummy"].status == "off" and connectors["broken"].status == "off"
    assert doctor.failed


def test_enabled_connector_with_missing_or_misplaced_settings(tmp_path):
    class NeedsKey(Connector):
        name = "needs_key"
        settings = (Setting("NEEDS_KEY_TOKEN"),)

    path = tmp_path / "connectors.yaml"
    path.write_text("connectors:\n  needs_key:\n    enabled: true\n    settings: {NEEDS_KEY_TOKEN: oops}\n"
                    "  ghost:\n    enabled: true\n")
    doctor = Doctor(make_settings(CONNECTORS_FILE=str(path)), offline=True, extra_connectors={"needs_key": NeedsKey}).run()
    connectors = by_name(doctor, "connectors")
    assert connectors["needs_key"].status == "fail"
    assert "missing NEEDS_KEY_TOKEN" in connectors["needs_key"].detail
    assert "not connectors.yaml" in connectors["needs_key"].detail
    assert connectors["ghost"].status == "fail" and "no such connector" in connectors["ghost"].detail


def test_dummy_enabled_and_checked_and_secrets_never_printed(tmp_path):
    settings = make_settings(CONNECTORS="dummy", DATABASE_URL="postgresql://app:supersecretpw@db.example.com:5432/mem",
                             ANTHROPIC_API_KEY="sk-ant-shouldneverappear", STORAGE_PATH=str(tmp_path))
    doctor = Doctor(settings, offline=True).run()
    assert by_name(doctor, "connectors")["dummy"].status == "ok"
    output = doctor.text() + doctor.json()
    assert "supersecretpw" not in output and "shouldneverappear" not in output
    assert "postgresql://db.example.com:5432/mem" in output
    assert json.loads(doctor.json())["ok"] is False  # graph and embeddings still missing


def test_online_checks_report_unreachable_parts(tmp_path):
    settings = make_settings(DATABASE_URL="postgresql://u:p@127.0.0.1:1/none", STORAGE_PATH=str(tmp_path),
                             CONNECTORS="dummy")
    doctor = Doctor(settings).run()
    reach = by_name(doctor, "reach")
    assert reach["database"].status == "fail"
    assert reach["storage"].status == "ok"
    assert by_name(doctor, "connectors")["dummy"].detail.startswith("enabled, makes 3 notes per run")


def test_an_error_without_a_message_is_still_reported(monkeypatch):
    def times_out(*args):
        raise TimeoutError

    monkeypatch.setattr("ai_knowledge_graph.doctor.pending", times_out)
    doctor = Doctor(make_settings(DATABASE_URL="postgresql://db.example.com/mem", STORAGE_BACKEND="none")).run()
    assert by_name(doctor, "reach")["database"].detail == "TimeoutError"
