from kobobridge.app import create_app


def test_reading_progress_survives_a_restart(config, upstream, tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    progress = {"StatusInfo": {"Status": "Reading"}}

    before = create_app(config, client=upstream).extensions["kobobridge"]
    before.reading_states.put("a-book", progress)

    after = create_app(config, client=upstream).extensions["kobobridge"]
    assert after.reading_states.get("a-book") == progress
