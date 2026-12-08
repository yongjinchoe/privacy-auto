from src.notification import telegram


class R:
    def __init__(self, body, code=200):
        self.body, self.status_code = body, code

    def json(self):
        return self.body


class S:
    def __init__(self):
        self.sent = []

    def get(self, url, timeout=None):
        return R({"result": [{"message": {"chat": {"id": 42, "type": "private"}}}]})

    def post(self, url, json=None, timeout=None):
        self.sent.append(json)
        return R({}, 200)


def test_chat_id_auto_discovery():
    s = S()
    assert telegram.send("hi", token="T", chat_id=None, session=s) is True
    assert s.sent[0]["chat_id"] == 42


def test_no_token_prints():
    assert telegram.send("hi", token=None, chat_id=None) is False
