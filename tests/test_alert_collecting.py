import pytest

from media_manager import alerts


@pytest.fixture
def sent(monkeypatch):
    out = []
    monkeypatch.setattr(alerts, "ENABLED", True)
    monkeypatch.setattr(alerts, "SEND_SUCCESS", True)
    monkeypatch.setattr(alerts, "TOPIC", "lab")
    monkeypatch.setattr(alerts.urllib.request, "urlopen", lambda req, timeout: out.append(req) or type("R", (), {"close": lambda s: None})())
    return out


def test_collecting_gathers_and_sends_nothing(sent):
    with alerts.collecting() as got:
        alerts.notify("Error", "boom", "Convert")
        alerts.notify("Success", "ok", "Podcasts")
    assert got == [("Error", "Convert", "boom"), ("Success", "Podcasts", "ok")]
    assert sent == []


def test_sending_resumes_after_collecting(sent):
    with alerts.collecting():
        pass
    alerts.notify("Error", "boom", "Convert")
    assert len(sent) == 1


def test_restored_after_exception(sent):
    with pytest.raises(RuntimeError):
        with alerts.collecting():
            raise RuntimeError("x")
    alerts.notify("Error", "boom", "Convert")
    assert len(sent) == 1


def test_send_summary_uses_normal_path(sent, monkeypatch):
    alerts.send_summary("Error", "msg", "Media Manager")
    assert len(sent) == 1
    monkeypatch.setattr(alerts, "SEND_SUCCESS", False)
    alerts.send_summary("Success", "msg", "Media Manager")
    assert len(sent) == 1
