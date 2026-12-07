"""Մուտքի կոդի իրական ուղարկման և սխալի դեպքում կրկնափորձի ստուգումներ։"""
import re

import pytest
import requests

from app.applicant import MAIL_UNAVAILABLE
from app.config import Config
from app.integrations import email as email_int
from conftest import csrf_from


def configure_resend(app):
    cfg = app.extensions["apaga_cfg"]
    cfg.EMAIL_BACKEND = "resend"
    cfg.RESEND_API_KEY = "test-key"
    cfg.EMAIL_FROM = "APAGA <login@example.test>"


def accepted_response():
    response = requests.Response()
    response.status_code = 200
    response._content = b'{"id":"test-message-id"}'
    return response


@pytest.mark.parametrize("production,hosted", [(True, False), (False, True)])
def test_hosted_file_backend_does_not_claim_to_send(app, db, production, hosted):
    cfg = app.extensions["apaga_cfg"]
    cfg.APP_ENV = "production" if production else "development"
    cfg.RUNNING_ON_RENDER = hosted
    client = app.test_client()
    page = client.get("/login")
    assert MAIL_UNAVAILABLE in page.get_data(as_text=True)
    result = client.post("/login", data={"email": "student@example.test", "notice_ack": "1", "csrf_token": csrf_from(page)})
    assert result.status_code == 200
    assert MAIL_UNAVAILABLE in result.get_data(as_text=True)
    assert db.val("SELECT COUNT(*) FROM otp_codes") == 0
    assert client.get("/login/verify?email=student@example.test").location.startswith("/login?")


def test_render_uses_https_email_by_default(monkeypatch):
    monkeypatch.setenv("RENDER", "true")
    monkeypatch.delenv("EMAIL_BACKEND", raising=False)
    cfg = Config()
    assert cfg.EMAIL_BACKEND == "resend"
    assert cfg.RUNNING_ON_RENDER


def test_resend_requires_a_key_before_issuing_a_code(app, db):
    configure_resend(app)
    app.extensions["apaga_cfg"].RESEND_API_KEY = ""
    client = app.test_client()
    page = client.get("/login")
    result = client.post("/login", data={"email": "student@example.test", "notice_ack": "1", "csrf_token": csrf_from(page)})
    assert result.status_code == 200
    assert MAIL_UNAVAILABLE in result.get_data(as_text=True)
    assert db.val("SELECT COUNT(*) FROM otp_codes") == 0


def test_resend_code_reaches_the_provider_and_verifies(app, db, monkeypatch):
    configure_resend(app)
    sent = []

    def send(url, **kwargs):
        sent.append((url, kwargs))
        return accepted_response()

    monkeypatch.setattr(email_int.requests, "post", send)
    client = app.test_client()
    page = client.get("/login")
    result = client.post("/login", data={"email": "student@example.test", "notice_ack": "1", "csrf_token": csrf_from(page)})
    assert result.status_code == 302
    assert result.location.startswith("/login/verify?")
    assert sent[0][0] == "https://api.resend.com/emails"
    request = sent[0][1]
    assert request["headers"] == {"Authorization": "Bearer test-key"}
    assert request["json"]["to"] == ["student@example.test"]
    assert request["json"]["from"] == "APAGA <login@example.test>"
    assert request["timeout"] == 20
    code = re.search(r"\b\d{6}\b", request["json"]["text"]).group()
    page = client.get(result.location)
    result = client.post("/login/verify", data={"email": "student@example.test", "code": code, "csrf_token": csrf_from(page)})
    assert result.status_code == 302
    assert result.location == "/me"
    assert db.val("SELECT COUNT(*) FROM applicants") == 1


@pytest.mark.parametrize("failure", ["rejected", "timeout", "bad_json", "missing_id"])
def test_failed_delivery_does_not_leave_an_unsent_valid_code(app, db, monkeypatch, failure):
    configure_resend(app)

    def fail(url, **kwargs):
        if failure == "timeout":
            raise requests.Timeout("test timeout")
        response = accepted_response()
        if failure == "rejected":
            response.status_code = 403
        elif failure == "bad_json":
            response._content = b"invalid-json"
        else:
            response._content = b"{}"
        return response

    monkeypatch.setattr(email_int.requests, "post", fail)
    client = app.test_client()
    page = client.get("/login")
    result = client.post("/login", data={"email": "student@example.test", "notice_ack": "1", "csrf_token": csrf_from(page)})
    assert result.status_code == 200
    assert "Նամակը հնարավոր չեղավ ուղարկել" in result.get_data(as_text=True)
    assert "test-key" not in result.get_data(as_text=True)
    assert db.val("SELECT COUNT(*) FROM otp_codes WHERE consumed=0") == 0


def test_failed_delivery_can_be_retried_without_cooldown(app, db, monkeypatch):
    configure_resend(app)
    settings = db.get_setting("otp")
    settings["resend_cooldown_seconds"] = 60
    db.set_setting("otp", settings)
    rejected = accepted_response()
    rejected.status_code = 503
    responses = iter([rejected, accepted_response()])
    monkeypatch.setattr(email_int.requests, "post", lambda *a, **kw: next(responses))
    client = app.test_client()
    page = client.get("/login")
    data = {"email": "student@example.test", "notice_ack": "1", "csrf_token": csrf_from(page)}
    assert client.post("/login", data=data).status_code == 200
    assert client.post("/login", data=data).status_code == 302
    assert db.val("SELECT COUNT(*) FROM otp_codes WHERE consumed=0") == 1
