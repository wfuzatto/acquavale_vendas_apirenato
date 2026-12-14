from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import time
from datetime import datetime, timedelta
from urllib.parse import urlsplit

import requests


class HikCentralError(RuntimeError):
    pass


def _visitor_info(row: dict) -> dict:
    info = (row.get("visitorInfo") or row.get("VisitorInfo") or row.get("visitorInfoList")
            or row.get("VisitorInfoList") or {})
    if isinstance(info, list):
        info = info[0] if info else {}
    if isinstance(info, dict):
        info = info.get("VisitorInfo") or info.get("visitorInfo") or info
    return info if isinstance(info, dict) else {}


def _same_iso_time(actual: str, expected: str) -> bool:
    try:
        return datetime.fromisoformat(actual.replace("Z", "+00:00")) == datetime.fromisoformat(expected.replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return False


def canonical_signature(path: str, key: str, secret: str, timestamp: str,
                        content_md5: str, nonce: str) -> str:
    canonical = (f"POST\n*/*\n{content_md5}\napplication/json\n"
                f"x-ca-key:{key}\nx-ca-nonce:{nonce}\n"
                f"x-ca-timestamp:{timestamp}\n{path}")
    digest = hmac.new(secret.encode(), canonical.encode(), hashlib.sha256).digest()
    return base64.b64encode(digest).decode("ascii")


class HikCentralClient:
    def __init__(self, base_url: str, key: str, secret: str, *, verify=True, session=None):
        split = urlsplit(base_url)
        if split.scheme != "https" or not split.netloc or split.path not in ("", "/"):
            raise HikCentralError("Informe a URL HTTPS do HikCentral, sem caminho.")
        if not key or not secret:
            raise HikCentralError("Configure AppKey e AppSecret do HikCentral.")
        self.base_url = base_url.rstrip("/")
        self.key, self.secret, self.verify = key, secret, verify
        self.session = session or requests.Session()
        self.session.trust_env = False

    def post(self, path: str, payload: dict | None = None) -> dict:
        if not path.startswith("/artemis/api/") or "?" in path or "#" in path:
            raise HikCentralError("Caminho OpenAPI inválido.")
        body = json.dumps(payload or {}, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        md5 = base64.b64encode(hashlib.md5(body).digest()).decode("ascii")
        timestamp, nonce = str(int(time.time() * 1000)), secrets.token_hex(16)
        headers = {
            "Accept": "*/*", "Content-Type": "application/json", "Content-MD5": md5,
            "x-ca-key": self.key, "x-ca-nonce": nonce, "x-ca-timestamp": timestamp,
            "x-ca-signature-headers": "x-ca-key,x-ca-nonce,x-ca-timestamp",
            "x-ca-signature": canonical_signature(path, self.key, self.secret, timestamp, md5, nonce),
            "userId": "admin",
        }
        try:
            response = self.session.post(self.base_url + path, data=body, headers=headers,
                                         timeout=(7, 25), verify=self.verify)
            response.raise_for_status()
            result = response.json()
        except requests.RequestException as exc:
            raise HikCentralError("Falha de conexão HTTPS com o HikCentral.") from exc
        except ValueError as exc:
            raise HikCentralError("O HikCentral não retornou JSON válido.") from exc
        if not isinstance(result, dict):
            raise HikCentralError("Resposta OpenAPI inesperada.")
        status = result.get("ResponseStatus") or {}
        code = str(result.get("code", status.get("ErrorCode", "0")))
        if code not in {"0", "success", "Success"}:
            message = str(status.get("ErrorMsg") or result.get("msg") or "HikCentral recusou a operação.")
            raise HikCentralError(f"HikCentral: {message[:240]}")
        return result

    def access_levels(self) -> list[dict]:
        found = []
        for page in range(1, 31):
            data = (self.post("/artemis/api/acs/v1/privilege/group",
                              {"pageNo": page, "pageSize": 100, "type": 2}).get("data") or {})
            rows = data.get("list") or []
            for row in rows:
                if row.get("privilegeGroupId") and row.get("privilegeGroupName"):
                    found.append({"id": str(row["privilegeGroupId"]),
                                  "name": str(row["privilegeGroupName"]),
                                  "elements": row.get("ElementList") or []})
            if len(rows) < 100 or page * 100 >= int(data.get("total", 0)):
                return found
        raise HikCentralError("Paginação de níveis Visitor incompleta.")

    def visitor_groups(self) -> list[dict]:
        data = self.post("/artemis/api/visitor/v1/visitorgroups",
                         {"SearchCriteria": {"visitorGroupName": ""}}).get("data") or {}
        group_list = data.get("VisitorGroupList") or data.get("visitorGroupList") or {}
        rows = group_list.get("VisitorGroup") or group_list.get("visitorGroup") or group_list.get("list") or []
        groups = []
        for row in rows:
            base = row.get("baseInfo") or row.get("BaseInfo") or row.get("visitorGroupBaseInfo") or {}
            name = str(base.get("name") or base.get("Name") or row.get("visitorGroupName") or row.get("name") or "").strip()
            gid = str(row.get("indexCode") or row.get("IndexCode") or "").strip()
            if name:
                groups.append({"id": gid, "name": name})
        return groups

    def visitor_application_status(self) -> dict[str, int]:
        data = self.post("/artemis/api/acs/v1/auth/applicationResult",
                         {"applicationResultType": 1, "type": 1}).get("data") or {}
        stats = data.get("statisticResult") or data.get("StatisticResult")
        if not isinstance(stats, dict):
            raise HikCentralError("O HikCentral não retornou as estatísticas de aplicação Visitor.")

        def count(name: str) -> int:
            raw = stats.get(name, 0)
            try:
                value = int(raw)
            except (TypeError, ValueError) as exc:
                raise HikCentralError("O HikCentral retornou uma contagem de aplicação inválida.") from exc
            if value < 0:
                raise HikCentralError("O HikCentral retornou uma contagem de aplicação inválida.")
            return value

        return {"unapplied": count("unApplicationCount"),
                "failed": count("applicationFailCount"),
                "edited_unapplied": count("editAndUnApplicationCount")}

    @staticmethod
    def access_info(level: dict) -> dict:
        raw_id = level["id"]
        try:
            raw_id = int(raw_id)
        except (ValueError, TypeError):
            pass
        return {"accessLevelList": [{"accessLevel": {"id": raw_id, "baseInfo": {"name": level["name"]}}}]}

    def create_appointment(self, visitor: dict, level: dict) -> tuple[str, str]:
        payload = {"receptionistId": "", "appointStartTime": visitor["entry_at"],
                   "appointEndTime": visitor["exit_at"], "visitReasonType": 4,
                   "visitReasonDetail": "Hospedagem / Day use", "accessInfo": self.access_info(level),
                   "visitorInfoList": [{"VisitorInfo": visitor["visitor_info"]}]}
        result = (self.post("/artemis/api/visitor/v2/appointment", payload).get("data") or {})
        aid = str(result.get("appointRecordId") or "").strip()
        vid = str(result.get("visitorId") or "").strip()
        if not aid or not vid:
            raise HikCentralError("Criação enviada sem IDs confirmados; consulte o HikCentral antes de repetir.")
        return aid, vid

    def update_appointment(self, appointment_id: str, visitor: dict, level: dict) -> tuple[str, str]:
        """Edit a pending reservation in place through HikCentral's v2 API.

        HikCentral may issue a new appointRecordId for an edited reservation,
        while retaining the same Visitor ID. Callers must read the reservation
        back before persisting the returned ID locally.
        """
        payload = {"appointRecordId": str(appointment_id),
                   "receptionistId": "",
                   "appointStartTime": visitor["entry_at"],
                   "appointEndTime": visitor["exit_at"],
                   "visitReasonType": 4,
                   "visitReasonDetail": "Hospedagem / Day use",
                   "accessInfo": self.access_info(level),
                   "visitorInfoList": [{"VisitorInfo": visitor["visitor_info"]}]}
        result = (self.post("/artemis/api/visitor/v2/appointment/update", payload).get("data") or {})
        returned_vid = str(result.get("visitorId") or visitor["visitor_id"])
        if returned_vid != str(visitor["visitor_id"]):
            raise HikCentralError("A edição retornou outro Visitor ID; operação exige conferência manual.")
        aid = str(result.get("appointRecordId") or "").strip()
        if not aid:
            raise HikCentralError("Edição enviada sem ID de reserva confirmado; consulte o HikCentral antes de repetir.")
        return aid, returned_vid

    def delete_appointment(self, appointment_id: str) -> None:
        self.post("/artemis/api/visitor/v1/appointment/single/delete",
                  {"appointRecordId": str(appointment_id)})

    def person_info(self, visitor_id: str) -> dict:
        data = self.post("/artemis/api/resource/v1/person/personId/personInfo",
                         {"personId": str(visitor_id)}).get("data") or {}
        if str(data.get("personId") or "") != str(visitor_id):
            raise HikCentralError("A consulta não confirmou o Visitor ID solicitado.")
        return data

    def visitor_details(self, visitor_id: str) -> dict:
        data = self.post("/artemis/api/visitor/v1/visitor/single/visitorinfo",
                         {"visitorId": str(visitor_id)}).get("data") or {}
        info = data.get("VisitorInfo") or data.get("visitorInfo") or data
        if not isinstance(info, dict) or str(info.get("visitorId") or "") != str(visitor_id):
            raise HikCentralError("Visitor Information não confirmou o ID solicitado.")
        return info

    def find_appointments_for_profile(self, visitor: dict) -> list[dict]:
        """Reconcile a create request whose response was lost after remote commit.

        Search the exact requested time window, then require an exact name and
        remark match. Callers must still verify card/gender and reject ambiguity.
        """
        entry_at, exit_at = visitor["entry_at"], visitor["exit_at"]
        start = (datetime.fromisoformat(entry_at) - timedelta(days=1)).isoformat(timespec="seconds")
        end = (datetime.fromisoformat(exit_at) + timedelta(days=1)).isoformat(timespec="seconds")
        matches = []
        for row in self.appointments_between(start, end)["list"]:
            info = _visitor_info(row)
            if (str(row.get("appointStatus", "")) == "0"
                    and _same_iso_time(str(row.get("appointStartTime") or ""), entry_at)
                    and _same_iso_time(str(row.get("appointEndTime") or ""), exit_at)
                    and str(info.get("visitorGivenName") or "").strip() == visitor["first_name"]
                    and str(info.get("visitorFamilyName") or "").strip() == visitor["last_name"]
                    and str(info.get("remark") or "").strip() == str(visitor.get("apartment") or "").strip()):
                matches.append(row)
        return matches

    def visitor_status(self, visitor_id: str, visit_time_point: str) -> str:
        data = self.post("/artemis/api/visitor/v1/appointment/getVisitorStatus",
                         {"visitorId": str(visitor_id), "visitTimePoint": visit_time_point}).get("data") or {}
        status = data.get("visitorStatus") if isinstance(data, dict) else None
        if status is None:
            raise HikCentralError("O HikCentral não retornou o status do visitante.")
        return str(status)

    def update_person(self, visitor_id: str, first: str, last: str, remark: str = "", *,
                      card_number: str | None = None, face_bytes: bytes | None = None) -> bool:
        payload = {"personId": str(visitor_id), "personGivenName": first,
                   "personFamilyName": last, "remark": remark}
        if card_number is not None:
            payload["cards"] = [{"cardNo": card_number}]
        try:
            self.post("/artemis/api/resource/v1/person/single/update", payload)
        except HikCentralError:
            # Some HCP builds return 3651/99999 after committing the profile.
            # The authoritative PersonInfo read below decides whether it stuck.
            pass
        expected_face = None
        if face_bytes is not None:
            expected_face = base64.b64encode(face_bytes).decode("ascii")
            try:
                self.post("/artemis/api/resource/v1/person/face/update",
                          {"personId": str(visitor_id), "faceData": expected_face})
            except HikCentralError:
                pass
        # Updating the central person record does not itself confirm that the new
        # person information has been applied to access-control devices.
        application_confirmed = True
        try:
            self.post("/artemis/api/visitor/v1/auth/reapplication",
                      {"visitorId": str(visitor_id)})
        except HikCentralError:
            application_confirmed = False
        observed = self.person_info(visitor_id)
        if (str(observed.get("personGivenName") or "").strip(),
                str(observed.get("personFamilyName") or "").strip(),
                str(observed.get("remark") or "").strip()) != (first, last, remark.strip()):
            raise HikCentralError("A ficha Person não confirmou nome, sobrenome e apartamento/Remark após a edição.")
        if card_number is not None:
            observed_cards = observed.get("cards") or []
            if not any(str(card.get("cardNo") or "").strip() == card_number for card in observed_cards
                       if isinstance(card, dict)):
                raise HikCentralError("Visitor Information não confirmou o cartão informado após a edição.")
        if expected_face is not None:
            photo = observed.get("personPhoto") or {}
            if not isinstance(photo, dict) or not str(photo.get("picUri") or "").strip():
                raise HikCentralError("Visitor Information não confirmou a nova foto facial após a edição.")
        return application_confirmed

    def appointments(self, entry_at: str, exit_at: str, page: int = 1, page_size: int = 100) -> dict:
        payload = {"pageNo": page, "pageSize": page_size, "appointState": -1,
                   "appointStartTime": entry_at, "appointEndTime": exit_at,
                   "sortField": "VisitingTime", "orderType": 1}
        return self.post("/artemis/api/visitor/v1/appointment/appointmentlist", payload).get("data") or {}

    def appointments_between(self, entry_at: str, exit_at: str, *, max_rows: int = 5000) -> dict:
        collected = []
        total = 0
        page_size = 100
        for page in range(1, max_rows // page_size + 2):
            data = self.appointments(entry_at, exit_at, page, page_size)
            rows = data.get("list") or []
            collected.extend(rows)
            total = int(data.get("total") or data.get("totalCount") or total)
            if len(rows) < page_size or (total and len(collected) >= total):
                return {**data, "list": collected, "total": total or len(collected)}
            if len(collected) >= max_rows:
                raise HikCentralError("A busca excedeu o limite de 5.000 reservas; reduza o período.")
        raise HikCentralError("A paginação de reservas excedeu o limite de segurança.")

    def find_appointment(self, appointment_id: str, entry_at: str, exit_at: str,
                         visitor_id: str) -> dict | None:
        start = (datetime.fromisoformat(entry_at) - timedelta(days=1)).isoformat(timespec="seconds")
        end = (datetime.fromisoformat(exit_at) + timedelta(days=1)).isoformat(timespec="seconds")
        rows = self.appointments_between(start, end)["list"]
        for row in rows:
            info = _visitor_info(row)
            aid = str(row.get("appointRecordId") or row.get("appointID") or row.get("appointId") or "")
            vid = str(info.get("visitorId") or info.get("visitorID") or "")
            row_start = str(row.get("appointStartTime") or "")
            row_end = str(row.get("appointEndTime") or "")
            if (aid == str(appointment_id) and vid == str(visitor_id)
                    and _same_iso_time(row_start, entry_at)
                    and _same_iso_time(row_end, exit_at)):
                return row
        return None

    def find_appointment_by_period(self, entry_at: str, exit_at: str, visitor_id: str) -> list[dict]:
        start = (datetime.fromisoformat(entry_at) - timedelta(days=1)).isoformat(timespec="seconds")
        end = (datetime.fromisoformat(exit_at) + timedelta(days=1)).isoformat(timespec="seconds")
        matches = []
        rows = self.appointments_between(start, end)["list"]
        for row in rows:
            info = _visitor_info(row)
            vid = str(info.get("visitorId") or info.get("visitorID") or "")
            row_start = str(row.get("appointStartTime") or "")
            row_end = str(row.get("appointEndTime") or "")
            if (vid == str(visitor_id) and _same_iso_time(row_start, entry_at)
                    and _same_iso_time(row_end, exit_at)):
                matches.append(row)
        return matches
