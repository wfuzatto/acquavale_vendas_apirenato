from app.renato_client import RenatoClient, RenatoApiError


class Response:
    def __init__(self, data):
        self.data = data

    def raise_for_status(self):
        pass

    def json(self):
        return self.data


class Session:
    def __init__(self, results):
        self.results = list(results)
        self.calls = []

    def post(self, url, **kwargs):
        self.calls.append((url, kwargs))
        return Response(self.results.pop(0))


def test_reservation_lookup_token_then_code_and_nights():
    session = Session([
        {"token": "temporary-token"},
        {"success": True, "data": {"numero_reserva": "RSV-123", "hospede_nome": "QA Cliente",
            "hospedes": [{"nome": "QA Cliente"}, {"nome": "Outro Hospede"}],
            "uh": "B-204", "data_checkin": "2026-12-20", "data_checkout": "2026-12-23",
            "adultos": 2, "criancas": 0, "status": "confirmada"}},
    ])
    client = RenatoClient("https://expresso.test/api/obter_token", "https://expresso.test/api/reserva",
                          "12345678900", "secret", session=session)
    result = client.lookup_code("RSV-123")
    assert result["guest_name"] == "QA Cliente"
    assert result["guest_names"] == ["QA Cliente", "Outro Hospede"]
    assert result["apartment"] == "B-204"
    assert (result["checkin_date"], result["checkout_date"], result["nights"]) == (
        "2026-12-20", "2026-12-23", 3)
    assert session.calls[0][1]["json"] == {"cpf": "12345678900", "password": "secret"}
    assert session.calls[1][1]["json"] == {"token": "temporary-token", "numero_reserva": "RSV-123"}


def test_lookup_rejects_cancelled_or_wrong_reservation():
    cancelled = Session([{"token": "t"}, {"data": {"numero_reserva": "RSV-1", "status": "cancelada",
        "data_checkin": "2026-12-20", "data_checkout": "2026-12-21"}}])
    client = RenatoClient("https://expresso.test/token", "https://expresso.test/reserva", "cpf", "pw",
                          session=cancelled)
    try:
        client.lookup_code("RSV-1")
    except RenatoApiError as exc:
        assert "não confirmada" in str(exc)
    else:
        raise AssertionError("Reserva cancelada não foi recusada")
