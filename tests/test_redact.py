import csv

import pytest
import requests

from src.core.redact import redact
from src.data.google_sheets import SheetsClient
from src.notification import telegram

TOKEN = "1234567890:FAKE_token-for_tests_only_ABCDEFGHIJK"


def boom(exc_type):
    def post(url, **kw):
        raise exc_type(f"HTTPSConnectionPool(host='api.telegram.org', port=443): Max retries exceeded with url: "
                       f"{url.split('telegram.org')[1]}")
    return post


@pytest.mark.parametrize("exc_type", [requests.ConnectionError, requests.Timeout, requests.exceptions.SSLError,
                                      requests.exceptions.ProxyError, requests.exceptions.ChunkedEncodingError])
def test_send_failure_never_raises_or_prints_token(monkeypatch, capsys, exc_type):
    monkeypatch.setattr(requests, "post", boom(exc_type))
    assert telegram.send("x", token=TOKEN, chat_id="1") is False
    out = capsys.readouterr()
    assert TOKEN not in out.out + out.err


@pytest.mark.parametrize("text", [
    f"url: /bot{TOKEN}/sendMessage", f"url: /bot{TOKEN.replace(':', '%3A')}/getUpdates", TOKEN,
    "Authorization: Bearer abc.def-ghi_123", "token eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.abcDEF123",
    "grant_type=client_credentials&client_id=AAAABBBB&client_secret=CCCCDDDD&scope=login", '{"access_token": "ZZZZYYYY"}'])
def test_patterns(text):
    out = redact(text)
    for s in (TOKEN, "FAKE_token", "abc.def", "eyJhbGci", "AAAABBBB", "CCCCDDDD", "ZZZZYYYY"):
        assert s not in out


def test_env_values_are_masked_anywhere(monkeypatch):
    monkeypatch.setenv("MERITZ_APP_SECRET", "s3cr3t-value/with+chars")
    monkeypatch.setenv("MERITZ_MAC_ADDRESS", "A1B2C3D4E5F6")
    assert redact("x s3cr3t-value/with+chars y A1B2C3D4E5F6") == "x *** y ***"


def test_ordinary_messages_are_unchanged():
    m = "시세 데이터 없음: 2026-12-15 종가 없음 / 일일 최대 매수금액 초과 1234.5 (한도 1000)"
    assert redact(m) == m


def test_error_log_file_and_console_have_no_token(monkeypatch, tmp_path, capsys):
    """실제 경로: 어떤 예외든 _err -> ERROR_LOG.csv(커밋 대상) + 콘솔."""
    import src.data.google_sheets as gs
    import src.main as main
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", TOKEN)
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "987654321")
    monkeypatch.delenv("GOOGLE_SHEET_ID", raising=False)
    monkeypatch.setattr(requests, "post", boom(requests.ConnectionError))
    monkeypatch.setattr(gs, "SheetsClient", lambda *a, **k: SheetsClient(out_dir=tmp_path))
    main._err("step", requests.ConnectionError(f"Max retries exceeded with url: /bot{TOKEN}/sendMessage"))
    text = (tmp_path / "ERROR_LOG.csv").read_text(encoding="utf-8-sig")
    out = capsys.readouterr()
    assert "step" in text and "***" in text
    assert TOKEN not in text + out.out + out.err
    assert len(list(csv.reader(text.splitlines()))) == 2
