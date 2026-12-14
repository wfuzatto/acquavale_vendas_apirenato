from datetime import datetime


class FakeHikCentral:
    def __init__(self):
        self.bookings = {}
        self.profiles = {}
        self.calls = []
        self.next_id = 100
        self.replacement_mode = "ok"
        self.create_mode = "ok"
        self.profile_update_mode = "ok"
        self.hide_cards_in_readback = False
        self.hide_faces_in_readback = False
        self.visitor_status_code = "0"
        self.visitor_status_error = False

    def create_appointment(self, visitor, level):
        self.calls.append("create_appointment")
        self.next_id += 1
        aid, vid = str(self.next_id), str(self.next_id + 1000)
        profile = dict(visitor["visitor_info"])
        profile["visitorId"] = vid
        self.profiles[vid] = profile
        self.bookings[aid] = {"visitor_id": vid, "start": visitor["entry_at"],
                              "end": visitor["exit_at"], "visitor_info": profile,
                              "level": dict(level), "appointStatus": 0}
        if self.create_mode == "response_lost":
            self.create_mode = "ok"
            raise TimeoutError("simulated lost create response")
        return aid, vid

    def find_appointments_for_profile(self, visitor):
        return [{"appointRecordId": aid, "visitorInfo": row["visitor_info"],
                 "appointStartTime": row["start"], "appointEndTime": row["end"],
                 "appointStatus": row["appointStatus"], "level": dict(row["level"])}
                for aid, row in self.bookings.items()
                if row["start"] == visitor["entry_at"] and row["end"] == visitor["exit_at"]
                and row["visitor_info"].get("visitorGivenName") == visitor["first_name"]
                and row["visitor_info"].get("visitorFamilyName") == visitor["last_name"]
                and row["visitor_info"].get("remark", "") == visitor.get("apartment", "")]

    def update_appointment(self, appointment_id, visitor, level):
        self.calls.append("update_appointment")
        if self.replacement_mode == "fail_before_create":
            self.replacement_mode = "ok"
            raise TimeoutError("simulated rejected update")
        self.next_id += 1
        aid = str(self.next_id)
        old = self.bookings.pop(str(appointment_id))
        profile = self.profiles[old["visitor_id"]]
        profile.update(visitor["visitor_info"])
        self.bookings[aid] = {"visitor_id": old["visitor_id"], "start": visitor["entry_at"],
                              "end": visitor["exit_at"], "visitor_info": dict(profile),
                              "level": dict(level), "appointStatus": 0}
        if self.replacement_mode == "response_lost":
            self.replacement_mode = "ok"
            raise TimeoutError("simulated lost update response")
        return aid, old["visitor_id"]

    def find_appointment(self, appointment_id, entry_at, exit_at, visitor_id):
        row = self.bookings.get(str(appointment_id))
        if (row and row["visitor_id"] == str(visitor_id)
                and row["start"] == entry_at and row["end"] == exit_at):
            if self.visitor_status_code == "3":
                row = {**row, "appointStatus": 2}
            elif self.visitor_status_code in {"1", "8", "9"}:
                row = {**row, "appointStatus": int(self.visitor_status_code)}
            return row
        return None

    def find_appointment_by_period(self, entry_at, exit_at, visitor_id):
        return [{"appointRecordId": aid, "visitorInfo": row["visitor_info"],
                 "appointStartTime": row["start"], "appointEndTime": row["end"],
                 "level": dict(row["level"])}
                for aid, row in self.bookings.items()
                if row["visitor_id"] == str(visitor_id) and row["start"] == entry_at and row["end"] == exit_at]

    def delete_appointment(self, appointment_id):
        self.calls.append("delete_appointment")
        self.bookings.pop(str(appointment_id), None)

    def update_person(self, visitor_id, first, last, remark="", *, card_number=None, face_bytes=None):
        self.calls.append("update_person")
        self.profiles[str(visitor_id)]["visitorGivenName"] = first
        self.profiles[str(visitor_id)]["visitorFamilyName"] = last
        self.profiles[str(visitor_id)]["remark"] = remark
        if card_number is not None:
            self.profiles[str(visitor_id)]["cards"] = [{"cardNo": card_number}]
        if face_bytes is not None:
            import base64
            self.profiles[str(visitor_id)]["faces"] = [{"faceData": base64.b64encode(face_bytes).decode("ascii")}]
        if self.profile_update_mode == "response_lost":
            self.profile_update_mode = "ok"
            raise TimeoutError("simulated profile update response lost")
        return True

    def person_info(self, visitor_id):
        result = {"personId": str(visitor_id),
                "personGivenName": self.profiles[str(visitor_id)]["visitorGivenName"],
                "personFamilyName": self.profiles[str(visitor_id)]["visitorFamilyName"],
                "remark": self.profiles[str(visitor_id)].get("remark", ""),
                "gender": self.profiles[str(visitor_id)].get("gender"),
                "cards": self.profiles[str(visitor_id)].get("cards", []),
                "personPhoto": ({"picUri": "fake-face-uri"}
                                if self.profiles[str(visitor_id)].get("faces") else {})}
        if self.hide_cards_in_readback:
            result.pop("cards", None)
        if self.hide_faces_in_readback:
            result.pop("personPhoto", None)
        return result

    def visitor_details(self, visitor_id):
        info = dict(self.profiles[str(visitor_id)])
        if self.hide_cards_in_readback:
            info.pop("cards", None)
        if self.hide_faces_in_readback:
            info.pop("faces", None)
        return info

    def visitor_status(self, visitor_id, visit_time_point):
        self.calls.append(("visitor_status", str(visitor_id), visit_time_point))
        if self.visitor_status_error:
            raise TimeoutError("simulated visitor status timeout")
        return self.visitor_status_code

    def appointments(self, start, end, page=1, page_size=100):
        self.calls.append(("appointments", start, end))
        rows = []
        for aid, row in self.bookings.items():
            if start <= row["start"] <= end or start <= row["end"] <= end:
                rows.append({"appointRecordId": aid, "appointStartTime": row["start"],
                         "appointEndTime": row["end"], "appointStatus": row.get("appointStatus", 0),
                         "visitorInfo": row["visitor_info"]})
        return {"list": rows, "total": len(rows)}

    def appointments_between(self, start, end):
        return self.appointments(start, end)

    def visitor_groups(self):
        return [{"id": "group-1", "name": "Hospedes Vale"}]

    def access_levels(self):
        return [{"id": "level-1", "name": "VISITANTE_VALE", "elements": []}]
