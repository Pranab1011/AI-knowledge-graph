import pytest
from conftest import make_settings

from context_engine import settings as s


def test_defaults_are_neutral_and_telemetry_is_off():
    settings = make_settings()
    assert settings.db_schema == "context"
    assert settings.default_group == "main"
    assert settings.profile == "default"
    assert settings.model == "claude-haiku-5-5"
    assert settings.embedding_model == "voyage-4" and settings.embedding_dimensions == 1024
    assert settings.storage_backend == "local"
    assert settings.connectors is None
    import os

    assert os.environ["GRAPHITI_TELEMETRY_ENABLED"] == "false"


def test_database_url_either_name():
    assert make_settings(DATABASE_URL="postgresql://a/b").database_url == "postgresql://a/b"
    assert make_settings(DATABASE_URL="postgresql://a/b", CONTEXT_DATABASE_URL="postgresql://c/d").database_url == "postgresql://c/d"


def test_connectors_list_empty_means_none():
    assert make_settings(CONNECTORS="").connectors == []
    assert make_settings(CONNECTORS="dummy, other").connectors == ["dummy", "other"]


@pytest.mark.parametrize("env", [{"CONTEXT_DB_SCHEMA": "Bad-Name"}, {"CONTEXT_DB_SCHEMA": "x; drop"},
                                 {"STORAGE_BACKEND": "ftp"}, {"CONTEXT_DEFAULT_GROUP": "Main Group"}])
def test_bad_values_are_refused(env):
    with pytest.raises(ValueError):
        make_settings(**env)


def test_neo4j_database_follows_auradb_instance():
    settings = make_settings(NEO4J_URI="neo4j+s://ab12cd34.databases.neo4j.io", NEO4J_PASSWORD="p")
    assert settings.neo4j() == ("neo4j+s://ab12cd34.databases.neo4j.io", "neo4j", "p", "ab12cd34")
    local = make_settings(NEO4J_URI="bolt://neo4j:7687", NEO4J_PASSWORD="p", NEO4J_USERNAME="graph")
    assert local.neo4j() == ("bolt://neo4j:7687", "graph", "p", "neo4j")


def test_env_file_never_overrides_the_environment(tmp_path):
    path = tmp_path / ".env"
    path.write_text("# comment\nA=from-file\nexport B='quoted'\n\nC=x=y\n")
    environ = {"A": "real"}
    added = s.load_env_file(path, environ)
    assert environ == {"A": "real", "B": "quoted", "C": "x=y"}
    assert sorted(added) == ["B", "C"]


class Response:
    def __init__(self, data=None, fail=False):
        self.data, self.fail = data, fail

    def raise_for_status(self):
        if self.fail:
            raise RuntimeError("503")

    def json(self):
        return self.data


def test_doppler_lays_secrets_over_the_environment_only_with_a_real_token():
    calls = []

    def get(url, **kwargs):
        calls.append(kwargs["headers"]["Authorization"])
        return Response({"ANTHROPIC_API_KEY": "from-doppler", "DOPPLER_PROJECT": "x"})

    assert s.load_doppler({}, get=get) == []
    environ = {"DOPPLER_TOKEN": "dp.st.test", "ANTHROPIC_API_KEY": "old"}
    assert s.load_doppler(environ, get=get) == ["ANTHROPIC_API_KEY"]
    assert environ["ANTHROPIC_API_KEY"] == "from-doppler" and "DOPPLER_PROJECT" not in environ
    assert calls == ["Bearer dp.st.test"]


def test_doppler_token_variable_can_be_renamed_and_failure_keeps_what_is_set():
    environ = {"CONTEXT_DOPPLER_TOKEN_VAR": "MY_TOKEN", "MY_TOKEN": "t", "X": "kept"}
    names = s.load_doppler(environ, get=lambda *a, **k: Response(fail=True), sleep=lambda _: None)
    assert names == [] and environ["X"] == "kept"


def test_cost():
    settings = make_settings(CONTEXT_PRICE_INPUT="1", CONTEXT_PRICE_OUTPUT="5")
    assert settings.cost_usd(1_000_000, 200_000) == pytest.approx(2.0)
