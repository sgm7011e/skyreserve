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