from __future__ import annotations

from datetime import date

import requests


class RenatoApiError(RuntimeError):
    pass


class RenatoClient:
    """Server-side adapter for the Expresso reservation API contract."""

    def __init__(self, token_url: str, reservation_url: str, cpf: str, password: str,
                 session=None, timeout: int = 20):
        self.token_url, self.reservation_url = token_url, reservation_url
        self.cpf, self.password = cpf, password
        self.session = session or requests.Session()
        self.timeout = max(5, min(45, int(timeout)))

    def lookup_code(self, code: str) -> dict:
        code = str(code or "").strip()
        if not code:
            raise RenatoApiError("Informe o código completo da reserva.")
        if not all(url.startswith("https://") for url in (self.token_url, self.reservation_url)):
            raise RenatoApiError("As URLs da API Renato/Expresso precisam usar HTTPS.")
        try:
            auth = self.session.post(self.token_url, json={"cpf": self.cpf, "password": self.password},
                                     timeout=self.timeout)
            auth.raise_for_status()
            token = str(auth.json().get("token") or "").strip()
            if not token:
                raise RenatoApiError("A API Renato não retornou um token válido.")
            response = self.session.post(self.reservation_url,
                                         json={"token": token, "numero_reserva": code},
                                         timeout=self.timeout)
            response.raise_for_status()
            raw = response.json()
        except RenatoApiError:
            raise
        except (requests.RequestException, ValueError) as exc:
            raise RenatoApiError("Falha de autenticação ou consulta na API Renato.") from exc
        if not isinstance(raw, dict) or raw.get("success") is False:
            raise RenatoApiError("A API Renato recusou ou retornou uma resposta inválida.")
        data = raw.get("data") or raw.get("reserva") or raw
        if not isinstance(data, dict):
            raise RenatoApiError("A API Renato retornou uma reserva em formato inválido.")
        if str(data.get("status") or "").lower() in {"fail", "error", "cancelada", "cancelado"}:
            raise RenatoApiError("Reserva não confirmada pela API Renato.")
        returned_code = str(data.get("numero_reserva") or data.get("reservation_code") or code)
        if returned_code != code:
            raise RenatoApiError("A API retornou uma reserva diferente da solicitada.")
        checkin = str(data.get("data_checkin") or data.get("checkin") or data.get("checkin_date") or "")[:10]
        checkout = str(data.get("data_checkout") or data.get("checkout") or data.get("checkout_date") or "")[:10]
        try:
            nights = (date.fromisoformat(checkout) - date.fromisoformat(checkin)).days
        except ValueError as exc:
            raise RenatoApiError("A reserva não trouxe datas ISO válidas.") from exc
        if nights < 1:
            raise RenatoApiError("A data de checkout deve ser posterior ao check-in.")
        guests = data.get("hospedes") or data.get("guests") or []
        guest_names = []
        if isinstance(guests, list):
            for guest in guests:
                name = (guest.get("nome") or guest.get("name") or "") if isinstance(guest, dict) else guest
                if str(name).strip():
                    guest_names.append(str(name).strip())
        guest_name = str(data.get("hospede_nome") or data.get("nome_hospede_principal") or
                         data.get("hospede_principal") or data.get("guest_name") or data.get("nome") or
                         (guest_names[0] if guest_names else ""))
        return {"reservation_code": returned_code,
                "guest_name": guest_name,
                "guest_names": guest_names,
                "apartment": str(data.get("uh") or data.get("unidade_habitacional") or data.get("apartamento") or data.get("room") or ""),
                "checkin_date": checkin, "checkout_date": checkout, "nights": nights,
                "guest_count": int(data.get("guest_count") or data.get("total_hospedes") or 0),
                "status": str(data.get("status") or "")}
