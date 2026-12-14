import base64
import hashlib
import hmac
import pytest

from app.hikcentral_client import HikCentralClient, HikCentralError, _visitor_info, canonical_signature


def test_artemis_canonical_signature_uses_exact_path_headers_and_sha256():
    path = "/artemis/api/visitor/v2/appointment"
    key, secret, timestamp, md5, nonce = "app-key", "app-secret", "1760000000000", "abc-md5", "nonce-1"
    canonical = (f"POST\n*/*\n{md5}\napplication/json\n"
                 f"x-ca-key:{key}\nx-ca-nonce:{nonce}\nx-ca-timestamp:{timestamp}\n{path}")
    expected = base64.b64encode(hmac.new(secret.encode(), canonical.encode(), hashlib.sha256).digest()).decode()
    assert canonical_signature(path, key, secret, timestamp, md5, nonce) == expected


def test_appointment_list_paginates_and_normalizes_wrapped_visitor_info():
    class Client(HikCentralClient):
        def __init__(self):
            self.pages = []

        def appointments(self, start, end, page=1, page_size=100):
            self.pages.append((start, end, page, page_size))
            if page == 1:
                return {"list": [{"appointRecordId": "1"}] * 100, "total": 101}
            return {"list": [{"appointRecordId": "101"}], "total": 101}

    client = Client()
    result = client.appointments_between("2026-12-20T00:00:00-03:00", "2026-12-31T23:59:59-03:00")
    assert len(result["list"]) == 101
    assert [x[2] for x in client.pages] == [1, 2]
    assert _visitor_info({"VisitorInfoList": [{"VisitorInfo": {"visitorId": "8"}}]}) == {"visitorId": "8"}


def test_appointment_confirmation_and_reconciliation_search_past_page_five():
    class Client(HikCentralClient):
        def __init__(self):
            self.pages = []
            self.rows = [{"appointRecordId": str(i),
                          "appointStartTime": "2026-12-20T00:00:00-03:00",
                          "appointEndTime": "2026-12-22T23:59:59-03:00",
                          "visitorInfo": {"visitorId": "other"}} for i in range(501)]
            self.rows.append({"appointRecordId": "target", "appointStartTime": "2026-12-20T00:00:00-03:00",
                              "appointEndTime": "2026-12-22T23:59:59-03:00",
                              "visitorInfo": {"visitorId": "visitor-7"}})

        def appointments(self, start, end, page=1, page_size=100):
            self.pages.append(page)
            offset = (page - 1) * page_size
            return {"list": self.rows[offset:offset + page_size], "total": len(self.rows)}

    client = Client()
    entry, exit = "2026-12-20T00:00:00-03:00", "2026-12-22T23:59:59-03:00"
    row = client.find_appointment("target", entry, exit, "visitor-7")
    assert row and row["appointRecordId"] == "target"
    assert max(client.pages) == 6
    client.pages.clear()
    matches = client.find_appointment_by_period(entry, exit, "visitor-7")
    assert [item["appointRecordId"] for item in matches] == ["target"]
    assert max(client.pages) == 6


def test_hikcentral_updates_existing_appointment_and_returns_rotated_reservation_id():
    class Response:
        def raise_for_status(self):
            pass

        def json(self):
            return {"code": "0", "data": {"appointRecordId": "new-appointment",
                                              "visitorId": "visitor-7"}}

    class Session:
        def __init__(self):
            self.calls = []

        def post(self, url, data, headers, timeout, verify):
            import json
            self.calls.append((url, json.loads(data)))
            return Response()

    session = Session()
    client = HikCentralClient("https://hik.example", "key", "secret", session=session)
    visitor = {"visitor_id": "visitor-7", "entry_at": "2026-12-21T09:00:00-03:00",
               "exit_at": "2026-12-22T17:00:00-03:00",
               "visitor_info": {"visitorGivenName": "QA", "visitorFamilyName": "Teste",
                                "remark": "UH-7"}}
    assert client.update_appointment("old-appointment", visitor,
                                     {"id": "level-2", "name": "VISITANTE_SERRA"}) == (
                                         "new-appointment", "visitor-7")
    url, payload = session.calls[0]
    assert url == "https://hik.example/artemis/api/visitor/v2/appointment/update"
    assert payload == {"appointRecordId": "old-appointment", "receptionistId": "",
                       "appointStartTime": visitor["entry_at"],
                       "appointEndTime": visitor["exit_at"], "visitReasonType": 4,
                       "visitReasonDetail": "Hospedagem / Day use",
                       "accessInfo": {"accessLevelList": [{"accessLevel": {
                           "id": "level-2", "baseInfo": {"name": "VISITANTE_SERRA"}}}]},
                       "visitorInfoList": [{"VisitorInfo": visitor["visitor_info"]}]}

def test_hikcentral_profile_edit_posts_fields_and_reads_back_person_info():
    class Response:
        def __init__(self, data):
            self.data = data

        def raise_for_status(self):
            pass

        def json(self):
            return self.data

    class Session:
        def __init__(self):
            self.calls = []

        def post(self, url, data, headers, timeout, verify):
            payload = __import__("json").loads(data)
            self.calls.append((url, payload))
            if url.endswith(("person/single/update", "auth/reapplication")):
                return Response({"code": "0", "data": ""})
            if url.endswith("personId/personInfo"):
                return Response({"code": "0", "data": {"personId": "12", "personGivenName": "QA",
                    "personFamilyName": "Teste", "remark": "UH-4"}})
            return Response({"code": "0", "data": {"visitorId": "12", "visitorGivenName": "QA",
                "visitorFamilyName": "Teste", "remark": "UH-4"}})

    session = Session()
    client = HikCentralClient("https://hik.example", "key", "secret", session=session)
    client.update_person("12", "QA", "Teste", "UH-4")
    assert session.calls[0][1] == {"personId": "12", "personGivenName": "QA",
        "personFamilyName": "Teste", "remark": "UH-4"}
    assert session.calls[1] == (
        "https://hik.example/artemis/api/visitor/v1/auth/reapplication",
        {"visitorId": "12"},
    )
    assert len(session.calls) == 3


def test_hikcentral_profile_edit_updates_card_and_face_before_reapplication():
    import base64
    face_bytes = b"\xff\xd8\xffqa-face"
    encoded_face = base64.b64encode(face_bytes).decode("ascii")

    class Response:
        def raise_for_status(self):
            pass

        def json(self):
            return {"code": "0", "data": ""}

    class Session:
        def __init__(self):
            self.calls = []

        def post(self, url, data, headers, timeout, verify):
            import json
            payload = json.loads(data)
            self.calls.append((url, payload))
            if url.endswith("personId/personInfo"):
                return type("R", (), {"raise_for_status": lambda _self: None,
                    "json": lambda _self: {"code": "0", "data": {"personId": "12",
                        "personGivenName": "QA", "personFamilyName": "Teste", "remark": "UH-4",
                        "cards": [{"cardNo": "NFC-99"}],
                        "personPhoto": {"picUri": "qa-photo-uri"}}}})()
            return Response()

    session = Session()
    client = HikCentralClient("https://hik.example", "key", "secret", session=session)
    client.update_person("12", "QA", "Teste", "UH-4", card_number="NFC-99",
                         face_bytes=face_bytes)
    assert session.calls[0] == ("https://hik.example/artemis/api/resource/v1/person/single/update",
        {"personId": "12", "personGivenName": "QA", "personFamilyName": "Teste",
         "remark": "UH-4", "cards": [{"cardNo": "NFC-99"}]})
    assert session.calls[1] == ("https://hik.example/artemis/api/resource/v1/person/face/update",
        {"personId": "12", "faceData": encoded_face})
    assert session.calls[2][0].endswith("/artemis/api/visitor/v1/auth/reapplication")
    assert len(session.calls) == 4


def test_profile_edit_reports_pending_device_reapplication_when_personinfo_is_saved():
    class Response:
        def __init__(self, data):
            self.data = data

        def raise_for_status(self):
            pass

        def json(self):
            return self.data

    class Session:
        def __init__(self):
            self.calls = []

        def post(self, url, data, headers, timeout, verify):
            import json
            self.calls.append((url, json.loads(data)))
            if url.endswith("auth/reapplication"):
                return Response({"code": "500", "msg": "Device application failed"})
            if url.endswith("personId/personInfo"):
                return Response({"code": "0", "data": {"personId": "12",
                    "personGivenName": "QA", "personFamilyName": "Teste", "remark": "UH-4"}})
            return Response({"code": "0", "data": ""})

    session = Session()
    client = HikCentralClient("https://hik.example", "key", "secret", session=session)
    assert client.update_person("12", "QA", "Teste", "UH-4") is False
    assert [url.rsplit("/", 1)[-1] for url, _ in session.calls] == [
        "update", "reapplication", "personInfo"]


def test_visitor_application_status_uses_hikcentral_stats_api():
    class Response:
        def raise_for_status(self):
            pass

        def json(self):
            return {"code": "0", "data": {"statisticResult": {
                "unApplicationCount": 3, "applicationFailCount": 2,
                "editAndUnApplicationCount": 1}}}

    class Session:
        def __init__(self):
            self.calls = []

        def post(self, url, data, headers, timeout, verify):
            import json
            self.calls.append((url, json.loads(data)))
            return Response()

    session = Session()
    client = HikCentralClient("https://hik.example", "key", "secret", session=session)
    assert client.visitor_application_status() == {"unapplied": 3, "failed": 2,
                                                   "edited_unapplied": 1}
    assert session.calls == [("https://hik.example/artemis/api/acs/v1/auth/applicationResult",
                              {"applicationResultType": 1, "type": 1})]


def test_visitor_status_uses_official_status_api_and_rejects_missing_status():
    class Response:
        def __init__(self, data):
            self.data = data

        def raise_for_status(self):
            pass

        def json(self):
            return self.data

    class Session:
        def __init__(self):
            self.calls = []
            self.response_data = {"code": "0", "data": {"visitorStatus": 3}}

        def post(self, url, data, headers, timeout, verify):
            import json
            self.calls.append((url, json.loads(data)))
            return Response(self.response_data)

    session = Session()
    client = HikCentralClient("https://hik.example", "key", "secret", session=session)
    assert client.visitor_status("12", "2026-12-13T18:30:00-03:00") == "3"
    assert session.calls == [("https://hik.example/artemis/api/visitor/v1/appointment/getVisitorStatus",
                              {"visitorId": "12", "visitTimePoint": "2026-12-13T18:30:00-03:00"})]
    session.response_data = {"code": "0", "data": {}}
    with pytest.raises(HikCentralError, match="não retornou o status"):
        client.visitor_status("12", "2026-12-13T18:30:00-03:00")
