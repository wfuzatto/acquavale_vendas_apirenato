from app.settings_store import get_values, set_values


def test_secret_settings_are_encrypted_and_round_trip(db_path):
    set_values({"hik_secret": "super-secret", "hik_url": "https://hik.example"})
    assert get_values()["hik_secret"] == "super-secret"
    assert get_values(reveal_secrets=False)["hik_secret"] == ""
    from app.database import connect
    with connect() as db:
        stored = db.execute("SELECT value,encrypted FROM settings WHERE name='hik_secret'").fetchone()
    assert stored["encrypted"] == 1
    assert stored["value"] != "super-secret"


def test_empty_secret_keeps_saved_value_while_empty_default_clears_it(db_path):
    set_values({"hik_secret": "saved-secret", "preferred_group": "Hóspedes Vale"})
    set_values({"hik_secret": "", "preferred_group": ""})
    assert get_values()["hik_secret"] == "saved-secret"
    assert get_values()["preferred_group"] == ""
