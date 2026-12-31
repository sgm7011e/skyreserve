import pytest
from fastapi.testclient import TestClient


@pytest.fixture(scope="module")
def client(tmp_path_factory):
    with pytest.MonkeyPatch.context() as m:
        db = tmp_path_factory.mktemp("db") / "test.db"
        m.setenv("DATABASE_URL", f"sqlite:///{db.as_posix()}")
        m.setenv("DISABLE_AUTH", "false")
        m.setenv("DUFFEL_API_KEY", "")

        from app.main import app

        with TestClient(app) as c:
            yield c


# REQ7: Flight endpoint failure tests
def test_invalid_date(client):
    assert client.get("/api/flights?date=invalid").status_code == 400


def test_flight_not_found(client):
    assert client.get("/api/flights/999999").status_code == 404


# REQ7: Authentication failure tests
def test_missing_token(client):
    assert client.get("/api/me").status_code == 401


def test_invalid_header(client):
    response = client.get("/api/me", headers={"Authorization": "invalid"})
    assert response.status_code == 401


# REQ7: Booking endpoint failure tests
def test_unauthorized_booking(client):
    assert client.get("/api/bookings/my").status_code == 401


def test_unauthorized_cancellation(client):
    assert client.delete("/api/bookings/1").status_code == 401


# Health endpoint success test
def test_health(client):
    assert client.get("/health").status_code == 200

# Mock an authenticated passenger
@pytest.fixture
def headers(monkeypatch):
    from app import auth

    monkeypatch.setattr(auth, "_verify_token", lambda token: {
        "sub": token,
        "name": "Test Passenger",
        "email": "test@example.com"
    })
    return {"Authorization": "Bearer test-user"}


# REQ5: Flight search and seat availability
def test_flight_search(client):
    flights = client.get("/api/flights").json()
    assert len(flights) > 0

    response = client.get(f"/api/flights/{flights[0]['id']}")
    assert response.status_code == 200
    assert len(response.json()["all_seats"]) == 40


# REQ5 and REQ7: Booking, double booking and cancellation
def test_booking_flow(client, headers):
    flight = client.get("/api/flights").json()[0]
    details = client.get(f"/api/flights/{flight['id']}").json()
    seat = next(s for s in details["all_seats"]
                if s not in details["booked_seats"])

    payload = {
        "flight_id": flight["id"],
        "passenger_name": "Test Passenger",
        "passenger_email": "test@example.com",
        "passport_number": "AB123456",
        "seat_number": seat
    }

    response = client.post("/api/bookings", json=payload, headers=headers)
    assert response.status_code == 201
    booking = response.json()

    duplicate = client.post("/api/bookings", json=payload, headers=headers)
    assert duplicate.status_code == 409

    assert client.get("/api/bookings/my", headers=headers).status_code == 200

    lookup = {
        "booking_ref": booking["booking_ref"],
        "last_name": "Passenger"
    }
    assert client.post("/api/checkin/lookup", json=lookup,
                       headers=headers).status_code == 200

    other = {"Authorization": "Bearer another-user"}
    assert client.delete(f"/api/bookings/{booking['id']}",
                         headers=other).status_code == 403

    assert client.delete(f"/api/bookings/{booking['id']}",
                         headers=headers).status_code == 200


# REQ7: Check-in failure tests
def test_checkin_empty_reference(client, headers):
    response = client.post("/api/checkin/lookup", headers=headers,
                           json={"booking_ref": "", "last_name": ""})
    assert response.status_code == 400


def test_checkin_booking_not_found(client, headers):
    response = client.post("/api/checkin/lookup", headers=headers,
                           json={"booking_ref": "INVALID", "last_name": "Test"})
    assert response.status_code == 404


# REQ7: Admin authorization
def test_passenger_cannot_reset_database(client, headers):
    assert client.post("/api/admin/reset", headers=headers).status_code == 403


def test_unauthorized_admin(client):
    assert client.post("/api/admin/reset").status_code == 401

def test_invalid_flight_id(client):
    assert client.get("/api/flights/invalid").status_code == 400


def test_user_profile(client, headers):
    assert client.get("/api/me", headers=headers).status_code == 200


def test_invalid_roundtrip_date(client):
    response = client.get(
        "/api/flights/roundtrip?origin=LLA&destination=ARN"
        "&date=invalid&return_date=invalid"
    )
    assert response.status_code == 400


def test_roundtrip_search(client):
    flights = client.get("/api/flights?origin=LLA&destination=ARN").json()
    date = flights[0]["departure_time"][:10]

    response = client.get(
        f"/api/flights/roundtrip?origin=LLA&destination=ARN"
        f"&date={date}&return_date={date}"
    )
    assert response.status_code == 200

def test_checkin_ownership(client, headers):
    flight = client.get("/api/flights").json()[0]
    details = client.get(f"/api/flights/{flight['id']}").json()
    seat = next(s for s in details["all_seats"]
                if s not in details["booked_seats"])

    response = client.post("/api/bookings", headers=headers, json={
        "flight_id": flight["id"],
        "passenger_name": "Security Test",
        "passenger_email": "security@example.com",
        "passport_number": "AB123456",
        "seat_number": seat
    })
    assert response.status_code == 201

    booking = response.json()
    payload = {
        "booking_ref": booking["booking_ref"],
        "last_name": "Test"
    }

    other = {"Authorization": "Bearer another-user"}

    assert client.post("/api/checkin/lookup", json=payload,
                       headers=other).status_code == 404

    assert client.post("/api/checkin/confirm", json=payload,
                       headers=other).status_code == 404

    assert client.post("/api/checkin/lookup", json=payload,
                       headers=headers).status_code == 200


def test_batch_booking_and_checkin_by_flight_number(client, headers):
    out_flights = client.get("/api/flights?origin=LLA&destination=ARN").json()
    ret_flights = client.get("/api/flights?origin=ARN&destination=LLA").json()
    f_out = out_flights[1]
    f_ret = ret_flights[0]

    # Validation failures (name, email, passport)
    assert client.post("/api/bookings", headers=headers, json={
        "flight_id": f_out["id"], "passenger_name": "Bad123",
        "passenger_email": "ok@example.com", "passport_number": "SE12345", "seat_number": "7A"
    }).status_code == 400
    assert client.post("/api/bookings", headers=headers, json={
        "flight_id": f_out["id"], "passenger_name": "Good Name",
        "passenger_email": "bad@localhost", "passport_number": "SE12345", "seat_number": "7A"
    }).status_code == 400
    assert client.post("/api/bookings", headers=headers, json={
        "flight_id": f_out["id"], "passenger_name": "Good Name",
        "passenger_email": "ok@example.com", "passport_number": "12", "seat_number": "7A"
    }).status_code == 400

    # Round-trip batch booking for 2 passengers shares 1 booking_ref
    batch_res = client.post("/api/bookings/batch", headers=headers, json={
        "legs": [
            {
                "flight_id": f_out["id"],
                "trip_type": "OUTBOUND",
                "passengers": [
                    {"passenger_name": "Alice Berg", "passenger_email": "alice@example.com", "passport_number": "SE111111", "seat_number": "7A"},
                    {"passenger_name": "Bob Lind", "passenger_email": "bob@example.com", "passport_number": "SE222222", "seat_number": "7B"},
                ],
            },
            {
                "flight_id": f_ret["id"],
                "trip_type": "RETURN",
                "passengers": [
                    {"passenger_name": "Alice Berg", "passenger_email": "alice@example.com", "passport_number": "SE111111", "seat_number": "8A"},
                    {"passenger_name": "Bob Lind", "passenger_email": "bob@example.com", "passport_number": "SE222222", "seat_number": "8B"},
                ],
            },
        ]
    })
    assert batch_res.status_code == 201
    rows = batch_res.json()
    assert len(rows) == 4
    assert len({r["booking_ref"] for r in rows}) == 1

    # Lookup by flight number + friend's last name
    fn_lookup = client.post("/api/checkin/lookup", headers=headers, json={
        "flight_number": f_out["flight_number"], "last_name": "Lind"
    })
    assert fn_lookup.status_code == 200
    assert len(fn_lookup.json()) == 2


def test_checkin_window_and_admin_reset(client, headers, monkeypatch):
    from datetime import timedelta
    from app import main as main_mod, auth as auth_mod

    # Find an upcoming flight >2h away so check-in is not open yet
    flights = client.get("/api/flights?origin=LLA&destination=ARN").json()
    far_flight = flights[-1]
    res = client.post("/api/bookings", headers=headers, json={
        "flight_id": far_flight["id"],
        "passenger_name": "Window Tester",
        "passenger_email": "window@example.com",
        "passport_number": "SE999888",
        "seat_number": "9A",
    })
    assert res.status_code == 201
    ref = res.json()["booking_ref"]

    # Too early (>1h before departure) -> 400
    early = client.post("/api/checkin/confirm", headers=headers, json={
        "booking_ref": ref, "last_name": "Tester"
    })
    assert early.status_code == 400

    # Simulate time within 30 minutes of departure -> 200
    dep_dt = main_mod._to_naive_dt(far_flight["departure_time"])
    monkeypatch.setattr(main_mod, "_now_local", lambda: dep_dt - timedelta(minutes=30))
    ok = client.post("/api/checkin/confirm", headers=headers, json={
        "booking_ref": ref, "last_name": "Tester"
    })
    assert ok.status_code == 200
    assert ok.json()[0]["checked_in"] is True

    # Admin reset succeeds with admin role
    monkeypatch.setattr(auth_mod, "_verify_token", lambda token: {
        "sub": "admin-1", "name": "Admin", "email": "admin@example.com",
        "realm_access": {"roles": ["admin"]}
    })
    assert client.post("/api/admin/reset", headers=headers).status_code == 200


def test_duffel_adapter_and_helpers(monkeypatch):
    from app.duffel import (
        DuffelAdapter, _extract_duffel_error, _slice_to_flight_dict,
        _offer_price_sek, _is_broken_sandbox_offer, _offer_slice_flight_numbers,
    )

    class FakeResp:
        def __init__(self, status_code, payload):
            self.status_code = status_code
            self._payload = payload
            self.text = str(payload)
        def json(self):
            return self._payload
        def raise_for_status(self):
            if self.status_code >= 400:
                import httpx
                raise httpx.HTTPStatusError("err", request=None, response=self)

    assert "internal error" in _extract_duffel_error(FakeResp(502, {"errors": [{"code": "airline_internal"}]})).lower()
    assert "expired" in _extract_duffel_error(FakeResp(422, {"errors": [{"code": "offer_expired", "message": "expired"}]})).lower()
    assert "email" in _extract_duffel_error(FakeResp(422, {"errors": [{"code": "invalid_email", "source": {"field": "email", "pointer": "/passengers/0/email"}, "message": "bad"}]})).lower()

    sample_offer = {
        "id": "off_1",
        "owner": {"iata_code": "BA"},
        "total_amount": "100.00",
        "total_currency": "EUR",
        "passengers": [{"id": "pas_1"}],
        "slices": [{
            "origin": {"iata_code": "ARN", "city_name": "Stockholm"},
            "destination": {"iata_code": "LHR", "city_name": "London"},
            "segments": [{
                "departing_at": "2099-01-01T10:00:00",
                "arriving_at": "2099-01-01T12:00:00",
                "operating_carrier": {"iata_code": "BA"},
                "operating_carrier_flight_number": "781",
            }],
        }],
    }
    assert _offer_price_sek(sample_offer) == 1150.0
    assert _is_broken_sandbox_offer(sample_offer) is False
    assert _is_broken_sandbox_offer({"owner": {"iata_code": "SK"}, "slices": []}) is True
    assert _offer_slice_flight_numbers(sample_offer) == ["BA781"]
    mapped = _slice_to_flight_dict("off_1", sample_offer["slices"][0], 1150.0)
    assert mapped["flight_number"] == "BA781"

    monkeypatch.setenv("DUFFEL_API_KEY", "duffel_test_fake")
    adapter = DuffelAdapter()

    class FakeClient:
        def __init__(self):
            self.order_calls = 0
        def post(self, path, **kwargs):
            if path == "/air/offer_requests":
                return FakeResp(201, {"data": {"offers": [sample_offer]}})
            if path == "/air/orders":
                self.order_calls += 1
                if self.order_calls == 1:
                    return FakeResp(422, {"errors": [{"code": "price_changed"}]})
                return FakeResp(201, {"data": {"id": "ord_123"}})
            if path == "/air/order_cancellations":
                return FakeResp(201, {"data": {"id": "can_1"}})
            return FakeResp(200, {"data": {}})
        def get(self, path, **kwargs):
            return FakeResp(200, {"data": sample_offer})

    adapter._client = FakeClient()
    flights = adapter.search_flights("ARN", "LHR", "2099-01-01")
    assert len(flights) == 1
    oid, err = adapter.create_order_for_group(
        offer_id="off_1",
        slices=[{"origin": "ARN", "destination": "LHR", "departure_date": "2099-01-01"}],
        passengers=[{"name": "Darren Chai", "email": "darren@example.com", "passport_number": "SE12345"}],
        target_flight_numbers=["BA781"],
    )
    assert oid == "ord_123" and err is None
    assert adapter.cancel_order("ord_123") is True


def test_auth_helpers(monkeypatch):
    from app import auth

    prof = auth._profile_from_claims({
        "sub": "u-1", "name": "Admin User", "email": "a@b.com",
        "realm_access": {"roles": ["admin"]}
    })
    assert prof.role == "admin"

    monkeypatch.setattr(auth, "DISABLE_AUTH", True)
    assert auth.get_current_user(None).user_id == auth.DEFAULT_MOCK_USER.user_id