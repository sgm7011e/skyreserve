import re
import uuid
import logging
from typing import List, Optional
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
from fastapi import FastAPI, Depends, HTTPException, Query, status
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy.orm import Session
from sqlalchemy.exc import IntegrityError
from sqlalchemy import func, text, and_, or_

logger = logging.getLogger(__name__)
STOCKHOLM_TZ = ZoneInfo("Europe/Stockholm")


def _now_local() -> datetime:
    return datetime.now(STOCKHOLM_TZ).replace(tzinfo=None)

from app.database import engine, Base, get_db
from app.models import Flight, Booking
from app.schemas import (
    FlightResponse,
    FlightDetailResponse,
    RoundTripOfferResponse,
    BookingCreateRequest,
    BatchBookingPassenger,
    BatchBookingLeg,
    BatchBookingCreateRequest,
    CheckInLookupRequest,
    CheckInConfirmRequest,
    BookingResponse,
    UserProfile,
    MessageResponse
)

NAME_REGEX = re.compile(r"^[A-Za-zÀ-ÖØ-öø-ÿ' -]{2,80}$")
EMAIL_REGEX = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
PASSPORT_REGEX = re.compile(r"^[A-Z0-9]{5,20}$")
from app.auth import get_current_user
from app.seed import seed_database, ALL_SEATS
from app.duffel import adapter as duffel_adapter

# Create database tables automatically on startup
Base.metadata.create_all(bind=engine)

app = FastAPI(
    title="SkyReserve API",
    description="Direct European Flight Booking Platform - M7011E Group 8",
    version="1.0.0"
)

# CORS: allow all origins for local dev; tightened at Traefik level in production
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


def _ensure_booking_schema():
    """Idempotent Postgres schema migration for live Duffel, bundled PNR, passport & check-in columns."""
    if engine.name != "postgresql":
        return
    statements = [
        "ALTER TABLE bookings ALTER COLUMN flight_id DROP NOT NULL;",
        "ALTER TABLE bookings DROP CONSTRAINT IF EXISTS bookings_booking_ref_key;",
        "DROP INDEX IF EXISTS ix_bookings_booking_ref;",
        "CREATE INDEX IF NOT EXISTS ix_bookings_booking_ref ON bookings (booking_ref);",
        "ALTER TABLE bookings ADD COLUMN IF NOT EXISTS flight_number VARCHAR(20);",
        "ALTER TABLE bookings ADD COLUMN IF NOT EXISTS origin VARCHAR(3);",
        "ALTER TABLE bookings ADD COLUMN IF NOT EXISTS destination VARCHAR(3);",
        "ALTER TABLE bookings ADD COLUMN IF NOT EXISTS departure_time TIMESTAMP;",
        "ALTER TABLE bookings ADD COLUMN IF NOT EXISTS duffel_offer_id VARCHAR(100);",
        "ALTER TABLE bookings ADD COLUMN IF NOT EXISTS duffel_order_id VARCHAR(100);",
        "ALTER TABLE bookings ADD COLUMN IF NOT EXISTS arrival_time TIMESTAMP;",
        "ALTER TABLE bookings ADD COLUMN IF NOT EXISTS trip_type VARCHAR(20);",
        "ALTER TABLE bookings ADD COLUMN IF NOT EXISTS passport_number VARCHAR(30);",
        "ALTER TABLE bookings ADD COLUMN IF NOT EXISTS checked_in BOOLEAN DEFAULT FALSE;",
        "ALTER TABLE bookings ADD COLUMN IF NOT EXISTS checked_in_at TIMESTAMP;",
    ]
    with engine.begin() as conn:
        for stmt in statements:
            conn.execute(text(stmt))

    # Create partial unique index to enforce one CONFIRMED seat per flight at DB level
    try:
        with engine.begin() as conn:
            conn.execute(text(
                "CREATE UNIQUE INDEX IF NOT EXISTS uq_active_flight_seat "
                "ON bookings (flight_number, origin, destination, departure_time, seat_number) "
                "WHERE status = 'CONFIRMED';"
            ))
    except Exception as exc:
        logger.warning("Could not create uq_active_flight_seat index (may contain legacy duplicates): %s", exc)


@app.on_event("startup")
def startup_event():
    _ensure_booking_schema()
    db = next(get_db())
    seed_database(db)


@app.get("/health", tags=["System"])
def health_check():
    """Health probe used by Kubernetes liveness & readiness checks."""
    return {
        "status": "healthy",
        "service": "skyreserve-backend",
        "group": "Group 8",
        "cluster_domain": "group-8-m7011e-ltu.se",
        "duffel_mode": "live" if duffel_adapter.is_live else "mock",
    }


@app.get("/api/me", response_model=UserProfile, tags=["Auth"])
def get_me(current_user: UserProfile = Depends(get_current_user)):
    """Returns the current authenticated passenger profile."""
    return current_user


def _to_naive_dt(val: Optional[datetime | str]) -> Optional[datetime]:
    if val is None or val == "":
        return None
    if isinstance(val, str):
        try:
            dt = datetime.fromisoformat(val)
        except ValueError:
            return None
    else:
        dt = val
    return dt.replace(tzinfo=None) if dt.tzinfo else dt


def _confirmed_bookings_for_flight(
    db: Session,
    local_flight_id: Optional[int] = None,
    offer_id: Optional[str] = None,
    flight_number: Optional[str] = None,
    origin: Optional[str] = None,
    destination: Optional[str] = None,
    departure_time: Optional[datetime] = None,
) -> List[Booking]:
    """Find all CONFIRMED bookings on a flight across both offer IDs and route snapshots."""
    filters = []
    if local_flight_id is not None:
        filters.append(Booking.flight_id == local_flight_id)
    if offer_id:
        filters.append(Booking.duffel_offer_id == offer_id)
    if flight_number and origin and destination and departure_time:
        filters.append(
            and_(
                Booking.flight_number == flight_number.strip(),
                Booking.origin == origin.strip().upper(),
                Booking.destination == destination.strip().upper(),
                Booking.departure_time == departure_time,
            )
        )
    if not filters:
        return []
    return db.query(Booking).filter(
        Booking.status == "CONFIRMED",
        or_(*filters),
    ).all()


def _compute_flight_lifecycle(
    status_val: str,
    dep: datetime,
    arr: Optional[datetime],
    checked_in: bool,
) -> tuple[str, bool, bool, Optional[datetime]]:
    """
    Compute lifecycle state for a booking:
    Returns (flight_status, can_checkin, can_cancel, checkin_opens_at).
    - Check-in opens 1h before departure and closes at departure.
    - Past/ongoing flights cannot be checked in or cancelled.
    """
    now = _now_local()
    arr_dt = arr or (dep + timedelta(hours=2))
    checkin_opens_at = dep - timedelta(hours=1)

    if status_val == "CANCELLED":
        return ("CANCELLED", False, False, None)
    if status_val == "FAILED":
        return ("FAILED", False, False, None)

    if now >= arr_dt:
        return ("COMPLETED", False, False, checkin_opens_at)
    if now >= dep:
        return ("ONGOING", False, False, checkin_opens_at)
    if now >= checkin_opens_at:
        return ("CHECKIN_OPEN", not checked_in, True, checkin_opens_at)
    return ("SCHEDULED", False, True, checkin_opens_at)


def _booking_to_response(b: Booking) -> BookingResponse:
    if b.flight is not None:
        fn = b.flight.flight_number
        orig = b.flight.origin
        dest = b.flight.destination
        dep = b.flight.departure_time
        arr = b.flight.arrival_time
    else:
        fn = b.flight_number or b.booking_ref
        orig = b.origin or ""
        dest = b.destination or ""
        dep = b.departure_time or b.created_at
        arr = b.arrival_time

    is_checked_in = bool(b.checked_in)
    flight_status, can_checkin, can_cancel, checkin_opens_at = _compute_flight_lifecycle(
        status_val=b.status,
        dep=dep,
        arr=arr,
        checked_in=is_checked_in,
    )

    return BookingResponse(
        id=b.id,
        booking_ref=b.booking_ref,
        flight_id=b.flight_id,
        flight_number=fn,
        origin=orig,
        destination=dest,
        departure_time=dep,
        arrival_time=arr,
        trip_type=b.trip_type or "ONE-WAY",
        passenger_name=b.passenger_name,
        passenger_email=b.passenger_email,
        passport_number=b.passport_number,
        seat_number=b.seat_number,
        status=b.status,
        checked_in=is_checked_in,
        checked_in_at=b.checked_in_at,
        flight_status=flight_status,
        can_checkin=can_checkin,
        can_cancel=can_cancel,
        checkin_opens_at=checkin_opens_at,
        created_at=b.created_at,
        duffel_offer_id=b.duffel_offer_id,
        duffel_order_id=b.duffel_order_id,
    )


# ---------------------------------------------------------------------------
# Flight search — routes through Duffel adapter (live or mock)
# ---------------------------------------------------------------------------

@app.get("/api/flights", response_model=List[FlightResponse], tags=["Flights"])
def search_flights(
    origin: Optional[str] = Query(None, description="Origin IATA code, e.g. LLA"),
    destination: Optional[str] = Query(None, description="Destination IATA code, e.g. ARN"),
    date: Optional[str] = Query(None, description="Flight date in YYYY-MM-DD format"),
    db: Session = Depends(get_db)
):
    """
    Search available direct flights by route and date.

    In LIVE mode (DUFFEL_API_KEY set): queries Duffel sandbox for real offers.
    In MOCK mode (no token): queries locally-seeded Flight rows.

    Both modes return the same response schema so the frontend never needs to care.
    """
    # Validate date format early so the user gets a 400, not a Duffel 422
    if date:
        try:
            datetime.strptime(date, "%Y-%m-%d")
        except ValueError:
            raise HTTPException(status_code=400, detail="Invalid date format. Use YYYY-MM-DD")

    results = duffel_adapter.search_flights(
        origin=origin or "",
        destination=destination or "",
        date=date or "",
        db=db,
    )

    # Subtract locally confirmed seats so live Duffel flight cards show real availability
    if duffel_adapter.is_live:
        for item in results:
            existing = _confirmed_bookings_for_flight(
                db=db,
                offer_id=item.get("duffel_offer_id"),
                flight_number=item.get("flight_number"),
                origin=item.get("origin"),
                destination=item.get("destination"),
                departure_time=_to_naive_dt(item.get("departure_time")),
            )
            booked_seats = {b.seat_number for b in existing}
            item["available_seats"] = max(0, item.get("total_seats", 40) - len(booked_seats))

    return results


@app.get("/api/flights/roundtrip", response_model=List[RoundTripOfferResponse], tags=["Flights"])
def search_roundtrip_flights(
    origin: str = Query(..., description="Origin IATA code, e.g. ARN"),
    destination: str = Query(..., description="Destination IATA code, e.g. LHR"),
    date: str = Query(..., description="Outbound date YYYY-MM-DD"),
    return_date: str = Query(..., description="Return date YYYY-MM-DD"),
    db: Session = Depends(get_db),
):
    """
    Search Skyscanner-style combined round-trip packages sorted by cheapest total fare.
    """
    for d_label, d_val in (("date", date), ("return_date", return_date)):
        try:
            datetime.strptime(d_val, "%Y-%m-%d")
        except ValueError:
            raise HTTPException(status_code=400, detail=f"Invalid {d_label} format. Use YYYY-MM-DD")

    bundles = duffel_adapter.search_roundtrip(
        origin=origin,
        destination=destination,
        departure_date=date,
        return_date=return_date,
        db=db,
    )

    if duffel_adapter.is_live:
        for bundle in bundles:
            for leg_key in ("outbound", "return_flight"):
                leg = bundle[leg_key]
                existing = _confirmed_bookings_for_flight(
                    db=db,
                    offer_id=leg.get("duffel_offer_id"),
                    flight_number=leg.get("flight_number"),
                    origin=leg.get("origin"),
                    destination=leg.get("destination"),
                    departure_time=_to_naive_dt(leg.get("departure_time")),
                )
                leg["available_seats"] = max(0, leg.get("total_seats", 40) - len({b.seat_number for b in existing}))
            bundle["available_seats"] = min(
                bundle["outbound"]["available_seats"],
                bundle["return_flight"]["available_seats"],
            )

    return bundles


@app.get("/api/flights/{flight_id}", response_model=FlightDetailResponse, tags=["Flights"])
def get_flight_details(
    flight_id: str,
    flight_number: Optional[str] = Query(None),
    origin: Optional[str] = Query(None),
    destination: Optional[str] = Query(None),
    departure_time: Optional[str] = Query(None),
    db: Session = Depends(get_db),
):
    """
    Fetch flight details + occupied seat map for visual seat selection.

    In mock mode: flight_id is an integer PK from the Flight table.
    In live mode: flight_id is a Duffel offer ID string — booked seats are
    checked against local Booking rows matching either duffel_offer_id or the flight route+time.
    """
    if flight_id.startswith("off_") or (duffel_adapter.is_live and not flight_id.isdigit()):
        dep_dt = _to_naive_dt(departure_time)
        confirmed = _confirmed_bookings_for_flight(
            db=db,
            offer_id=flight_id,
            flight_number=flight_number,
            origin=origin,
            destination=destination,
            departure_time=dep_dt,
        )
        booked_seats = sorted({b.seat_number for b in confirmed})
        return FlightDetailResponse(
            id=flight_id,
            duffel_offer_id=flight_id,
            flight_number=flight_number or "",
            origin=(origin or "").upper(),
            origin_city="",
            destination=(destination or "").upper(),
            destination_city="",
            departure_time=dep_dt or datetime.utcnow(),
            arrival_time=dep_dt or datetime.utcnow(),
            price_sek=0.0,
            total_seats=40,
            available_seats=max(0, 40 - len(booked_seats)),
            booked_seats=booked_seats,
            all_seats=ALL_SEATS,
        )

    # Mock mode: look up local Flight row
    try:
        fid = int(flight_id)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid flight ID")

    flight = db.query(Flight).filter(Flight.id == fid).first()
    if not flight:
        raise HTTPException(status_code=404, detail="Flight not found")

    booked_seats = [
        b.seat_number for b in flight.bookings
        if b.status == "CONFIRMED"
    ]

    return FlightDetailResponse(
        id=flight.id,
        flight_number=flight.flight_number,
        origin=flight.origin,
        origin_city=flight.origin_city,
        destination=flight.destination,
        destination_city=flight.destination_city,
        departure_time=flight.departure_time,
        arrival_time=flight.arrival_time,
        price_sek=flight.price_sek,
        total_seats=flight.total_seats,
        available_seats=flight.available_seats,
        booked_seats=booked_seats,
        all_seats=ALL_SEATS
    )


# ---------------------------------------------------------------------------
# Booking creation — ACID local records + optional Duffel orders (Saga pattern)
# ---------------------------------------------------------------------------

def _reserve_legs(
    legs: List[BatchBookingLeg],
    current_user: UserProfile,
    db: Session,
) -> List[BookingResponse]:
    if not legs:
        raise HTTPException(status_code=400, detail="At least one flight leg is required.")

    now_local = _now_local()

    # Pre-acquire sorted PostgreSQL advisory locks on all flights in the batch to prevent
    # deadlocks and eliminate concurrent double-booking races on live Duffel + mock flights.
    if engine.name == "postgresql":
        lock_keys = sorted({
            f"{(leg.flight_number or '').strip()}|{(leg.origin or '').strip().upper()}|{(leg.destination or '').strip().upper()}|{_to_naive_dt(leg.departure_time)}|{leg.flight_id}"
            for leg in legs
        })
        for lkey in lock_keys:
            db.execute(text("SELECT pg_advisory_xact_lock(hashtext(:k))"), {"k": lkey})

    prepared_legs = []
    # Step 1: Validate every leg and every passenger before mutating DB or calling Duffel
    for leg in legs:
        if not leg.passengers:
            raise HTTPException(status_code=400, detail="At least one passenger is required per flight.")

        raw_flight_id = str(leg.flight_id).strip()
        is_duffel_offer = bool(leg.duffel_offer_id) or not raw_flight_id.isdigit()

        local_flight_id: Optional[int] = None
        offer_id: Optional[str] = None
        flight: Optional[Flight] = None

        if is_duffel_offer:
            offer_id = (leg.duffel_offer_id or raw_flight_id).strip()
            resp_flight_number = (leg.flight_number or "DIRECT")[:20]
            resp_origin = (leg.origin or "")[:3].upper()
            resp_destination = (leg.destination or "")[:3].upper()
            resp_departure = _to_naive_dt(leg.departure_time) or now_local
            resp_arrival = _to_naive_dt(leg.arrival_time)
        else:
            local_flight_id = int(raw_flight_id)
            flight_query = db.query(Flight).filter(Flight.id == local_flight_id)
            if engine.name == "postgresql":
                flight = flight_query.with_for_update().first()
            else:
                flight = flight_query.first()

            if not flight:
                raise HTTPException(status_code=404, detail="Flight not found")
            if flight.available_seats < len(leg.passengers):
                raise HTTPException(status_code=409, detail="Not enough available seats on this flight")

            resp_flight_number = flight.flight_number
            resp_origin = flight.origin
            resp_destination = flight.destination
            resp_departure = flight.departure_time
            resp_arrival = flight.arrival_time

        if resp_departure <= now_local:
            raise HTTPException(
                status_code=400,
                detail=f"Flight {resp_flight_number} has already departed and can no longer be booked."
            )

        if engine.name == "postgresql":
            db.execute(
                text("SELECT pg_advisory_xact_lock(hashtext(:k))"),
                {"k": f"flight:{resp_flight_number}|{resp_origin}|{resp_destination}|{resp_departure.isoformat()}"},
            )

        existing_confirmed = _confirmed_bookings_for_flight(
            db=db,
            local_flight_id=local_flight_id,
            offer_id=offer_id,
            flight_number=resp_flight_number,
            origin=resp_origin,
            destination=resp_destination,
            departure_time=resp_departure,
        )
        taken_seats = {b.seat_number: b for b in existing_confirmed}
        batch_seats = set()
        batch_emails = set()

        validated_passengers = []
        for idx, p in enumerate(leg.passengers):
            p_name = p.passenger_name.strip()
            p_email = p.passenger_email.strip()
            p_email_lower = p_email.lower()
            passport = re.sub(r"[\s-]+", "", p.passport_number.strip().upper())
            seat = p.seat_number.upper().strip()

            if not p_name or not NAME_REGEX.match(p_name):
                raise HTTPException(
                    status_code=400,
                    detail=f"Passenger {idx + 1}: Invalid name '{p_name or '(empty)'}'. Use letters only (e.g. 'Darren Chai')."
                )
            if not EMAIL_REGEX.match(p_email):
                raise HTTPException(
                    status_code=400,
                    detail=f"Passenger {idx + 1} ({p_name}): Invalid email '{p_email}'. Use format name@example.com."
                )
            if not PASSPORT_REGEX.match(passport):
                raise HTTPException(
                    status_code=400,
                    detail=f"Passenger {idx + 1} ({p_name}): Invalid passport number. Enter 5-20 letters/numbers (e.g. A12345678)."
                )
            if seat not in ALL_SEATS:
                raise HTTPException(status_code=400, detail=f"Invalid seat number: {seat}")
            if seat in batch_seats:
                raise HTTPException(status_code=400, detail=f"Seat {seat} is selected for multiple passengers.")
            if p_email_lower in batch_emails:
                raise HTTPException(status_code=400, detail=f"Duplicate passenger email {p_email} on the same flight.")

            if seat in taken_seats:
                raise HTTPException(
                    status_code=409,
                    detail=f"Seat {seat} has already been reserved by another passenger."
                )

            dup_passenger = next(
                (
                    b for b in existing_confirmed
                    if b.passenger_email.strip().lower() == p_email_lower
                    or (b.user_id == current_user.user_id and b.passenger_name.strip().lower() == p_name.lower())
                ),
                None,
            )
            if dup_passenger:
                raise HTTPException(
                    status_code=409,
                    detail=f"{p_name} already has a confirmed seat ({dup_passenger.seat_number}) on flight {resp_flight_number}. Use 'Add Another Passenger' with a friend's details to book for someone else."
                )

            batch_seats.add(seat)
            batch_emails.add(p_email_lower)
            validated_passengers.append((p_name, p_email, passport, seat))

        prepared_legs.append({
            "flight": flight,
            "local_flight_id": local_flight_id,
            "offer_id": offer_id,
            "flight_number": resp_flight_number,
            "origin": resp_origin,
            "destination": resp_destination,
            "departure_time": resp_departure,
            "arrival_time": resp_arrival,
            "trip_type": (leg.trip_type or "ONE-WAY").upper(),
            "passengers": validated_passengers,
        })

    # Step 2: Persist confirmed local Booking records under ONE shared booking reference (PNR)
    shared_booking_ref = f"BK-{uuid.uuid4().hex[:6].upper()}"
    created_bookings: List[Booking] = []
    decremented_flights: List[tuple[Flight, int]] = []

    for item in prepared_legs:
        flight = item["flight"]
        for p_name, p_email, passport, seat in item["passengers"]:
            booking = Booking(
                booking_ref=shared_booking_ref,
                flight_id=item["local_flight_id"],
                user_id=current_user.user_id,
                passenger_name=p_name,
                passenger_email=p_email,
                passport_number=passport,
                seat_number=seat,
                status="CONFIRMED",
                checked_in=False,
                flight_number=item["flight_number"],
                origin=item["origin"],
                destination=item["destination"],
                departure_time=item["departure_time"],
                arrival_time=item["arrival_time"],
                trip_type=item["trip_type"],
                duffel_offer_id=item["offer_id"],
                duffel_order_id=None,
            )
            db.add(booking)
            created_bookings.append(booking)

        if flight is not None:
            count = len(item["passengers"])
            flight.available_seats -= count
            decremented_flights.append((flight, count))

    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(
            status_code=409,
            detail="One of the selected seats was just reserved by another passenger. Please choose another seat."
        )
    for b in created_bookings:
        db.refresh(b)

    # Step 3: Saga — create ONE Duffel order per offer group (fast, multi-pax + round-trip)
    if duffel_adapter.is_live:
        created_duffel_orders: List[str] = []

        # Group bookings by offer_id so round-trips + friends confirm in a single Duffel order
        offer_groups: dict[str, dict] = {}
        for booking in created_bookings:
            if not booking.duffel_offer_id:
                continue
            key = booking.duffel_offer_id
            grp = offer_groups.setdefault(key, {
                "offer_id": key,
                "bookings": [],
                "slices": [],
                "slice_keys": set(),
                "flight_numbers": [],
                "passengers": [],
                "pax_keys": set(),
            })
            grp["bookings"].append(booking)

            dep_date = (booking.departure_time or datetime.utcnow()).strftime("%Y-%m-%d")
            s_key = (booking.origin, booking.destination, dep_date, booking.flight_number)
            if s_key not in grp["slice_keys"]:
                grp["slice_keys"].add(s_key)
                grp["slices"].append({
                    "origin": booking.origin or "",
                    "destination": booking.destination or "",
                    "departure_date": dep_date,
                })
                grp["flight_numbers"].append(booking.flight_number or "")

            p_key = booking.passenger_email.strip().lower()
            if p_key not in grp["pax_keys"]:
                grp["pax_keys"].add(p_key)
                grp["passengers"].append({
                    "name": booking.passenger_name,
                    "email": booking.passenger_email,
                    "passport_number": booking.passport_number or "",
                })

        for grp in offer_groups.values():
            target_offer_id = grp["offer_id"]
            already_ordered_in_db = db.query(Booking.id).filter(
                Booking.duffel_offer_id == target_offer_id,
                Booking.duffel_order_id.isnot(None),
            ).first() is not None

            order_id, err_detail = duffel_adapter.create_order_for_group(
                offer_id=target_offer_id,
                slices=grp["slices"],
                passengers=grp["passengers"],
                target_flight_numbers=grp["flight_numbers"],
                force_fresh_offer=already_ordered_in_db,
            )

            if order_id:
                created_duffel_orders.append(order_id)
                for b in grp["bookings"]:
                    b.duffel_order_id = order_id
            else:
                # Saga compensation: void any orders created in this batch + fail local records
                for oid in created_duffel_orders:
                    duffel_adapter.cancel_order(oid)
                for b in created_bookings:
                    b.status = "FAILED"
                for fl, cnt in decremented_flights:
                    fl.available_seats += cnt
                db.commit()

                err_text = err_detail or "Flight reservation could not be confirmed with the airline. Please try again."
                status_code = (
                    400
                    if any(w in err_text.lower() for w in ("invalid", "passenger", "email", "passport", "name", "expired"))
                    else 502
                )
                raise HTTPException(status_code=status_code, detail=err_text)

        db.commit()
        for b in created_bookings:
            db.refresh(b)

    return [_booking_to_response(b) for b in created_bookings]


@app.post("/api/bookings", response_model=BookingResponse, status_code=status.HTTP_201_CREATED, tags=["Bookings"],
          responses={400: {"description": "Invalid booking"},
                     401: {"description": "Unauthorised"},
                     409: {"description": "Booking conflict"}})
def create_booking(
    payload: BookingCreateRequest,
    current_user: UserProfile = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """ACID single-passenger flight reservation with duplicate-passenger protection & Saga compensation."""
    leg = BatchBookingLeg(
        flight_id=payload.flight_id,
        duffel_offer_id=payload.duffel_offer_id,
        flight_number=payload.flight_number,
        origin=payload.origin,
        destination=payload.destination,
        departure_time=payload.departure_time,
        arrival_time=payload.arrival_time,
        trip_type=payload.trip_type or "ONE-WAY",
        passengers=[
            BatchBookingPassenger(
                passenger_name=payload.passenger_name,
                passenger_email=payload.passenger_email,
                passport_number=payload.passport_number,
                seat_number=payload.seat_number,
            )
        ],
    )
    return _reserve_legs([leg], current_user, db)[0]


@app.post("/api/bookings/batch", response_model=List[BookingResponse], status_code=status.HTTP_201_CREATED, tags=["Bookings"])
def create_bookings_batch(
    payload: BatchBookingCreateRequest,
    current_user: UserProfile = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Reserve one-way or round-trip flights for one or multiple passengers (friends) atomically."""
    return _reserve_legs(payload.legs, current_user, db)


@app.get("/api/bookings/my", response_model=List[BookingResponse], tags=["Bookings"])
def get_my_bookings(
    current_user: UserProfile = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """Retrieve all flight bookings for the current passenger."""
    bookings = db.query(Booking).filter(
        Booking.user_id == current_user.user_id
    ).order_by(Booking.created_at.desc()).all()

    return [_booking_to_response(b) for b in bookings]


# ---------------------------------------------------------------------------
# Online Check-In — Lookup & Confirm by Booking Reference + Any Passenger Last Name
# (Works across accounts: any passenger in the bundle can check in anywhere)
# ---------------------------------------------------------------------------

def _matches_last_name(full_name: str, target_last_name: str) -> bool:
    cleaned = (full_name or "").strip()
    parts = cleaned.split()
    if not parts:
        return False
    target = target_last_name.strip().lower()
    if cleaned.lower() == target:
        return True
    if parts[-1].lower() == target:
        return True
    if len(parts) >= 2 and " ".join(parts[1:]).lower() == target:
        return True
    return False


def _find_bundled_bookings(
    db: Session,
    booking_ref: Optional[str],
    flight_number: Optional[str],
    last_name: str,
    current_user: UserProfile,
) -> List[Booking]:
    ref = (booking_ref or "").strip().upper()
    ref_clean = re.sub(r"\s+", "", ref)
    fn = (flight_number or "").strip().upper()
    fn_clean = re.sub(r"\s+", "", fn)
    lname = (last_name or "").strip()
    if (not ref and not fn) or not lname:
        raise HTTPException(
            status_code=400,
            detail="Booking reference or flight number, and passenger last name are required.",
        )

    query = (
        db.query(Booking)
        .outerjoin(Flight, Booking.flight_id == Flight.id)
        .filter(Booking.status != "FAILED")
    )

    if ref and fn:
        query = query.filter(
            func.upper(Booking.booking_ref) == ref,
            or_(func.upper(Booking.flight_number) == fn_clean, func.upper(Flight.flight_number) == fn_clean),
        )
    elif ref:
        query = query.filter(
            or_(
                func.upper(Booking.booking_ref) == ref,
                func.upper(Booking.flight_number) == ref_clean,
                func.upper(Flight.flight_number) == ref_clean,
            )
        )
    else:
        query = query.filter(
            or_(
                func.upper(Booking.flight_number) == fn_clean,
                func.upper(Flight.flight_number) == fn_clean,
                func.upper(Booking.booking_ref) == fn,
            )
        )

    all_rows = query.order_by(Booking.departure_time.asc(), Booking.id.asc()).all()

    # REQ20: Restrict booking access to the owner or admin
    if current_user.role != "admin":
        rows = [b for b in all_rows if b.user_id == current_user.user_id]
    else:
        rows = all_rows

    matching_refs = {b.booking_ref for b in rows if _matches_last_name(b.passenger_name, lname)}
    if not matching_refs:
        if any(_matches_last_name(b.passenger_name, lname) for b in all_rows):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="This booking belongs to a different account. Sign in with the account used to book it."
            )
        raise HTTPException(
            status_code=404,
            detail="No booking found matching that Booking Reference / Flight Number and Passenger Last Name."
        )
    return [b for b in rows if b.booking_ref in matching_refs]


@app.post("/api/checkin/lookup", response_model=List[BookingResponse], tags=["Check-In"])
def lookup_checkin_booking(
    payload: CheckInLookupRequest,
    current_user: UserProfile = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Find flights & passengers by Booking Reference or Flight Number plus a passenger's last name."""
    rows = _find_bundled_bookings(db, payload.booking_ref, payload.flight_number, payload.last_name, current_user)
    return [_booking_to_response(b) for b in rows]


@app.post("/api/checkin/confirm", response_model=List[BookingResponse], tags=["Check-In"])
def confirm_checkin(
    payload: CheckInConfirmRequest,
    current_user: UserProfile = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Check in selected (or all eligible) passengers/flights within the 1h pre-departure window."""
    rows = _find_bundled_bookings(db, payload.booking_ref, payload.flight_number, payload.last_name, current_user)
    target_ids = set(payload.booking_ids) if payload.booking_ids else None

    confirmed_targets = [
        b for b in rows
        if b.status == "CONFIRMED" and (target_ids is None or b.id in target_ids)
    ]
    if not confirmed_targets:
        raise HTTPException(
            status_code=400,
            detail="No confirmed flights available to check in for this booking."
        )

    now = _now_local()
    eligible: List[Booking] = []
    reasons: List[str] = []

    for b in confirmed_targets:
        dep = b.flight.departure_time if b.flight is not None else (b.departure_time or b.created_at)
        arr = b.flight.arrival_time if b.flight is not None else b.arrival_time
        flight_status, can_checkin, _, opens_at = _compute_flight_lifecycle(
            b.status, dep, arr, bool(b.checked_in)
        )
        if can_checkin:
            eligible.append(b)
        elif flight_status == "COMPLETED":
            reasons.append(f"Flight {b.flight_number or ''} has already completed.")
        elif flight_status == "ONGOING":
            reasons.append(f"Flight {b.flight_number or ''} is currently ongoing and check-in has closed.")
        elif flight_status == "SCHEDULED" and opens_at is not None:
            reasons.append(
                f"You can't check in yet — check-in for {b.flight_number or 'this flight'} is only allowed 1 hour before departure (opens {opens_at.strftime('%Y-%m-%d %H:%M')})."
            )
        elif b.checked_in:
            reasons.append(f"Seat {b.seat_number} on {b.flight_number or 'flight'} is already checked in.")

    if not eligible:
        raise HTTPException(
            status_code=400,
            detail=reasons[0] if reasons else "No flights are currently eligible for check-in."
        )

    for b in eligible:
        b.checked_in = True
        b.checked_in_at = now
    db.commit()

    for b in rows:
        db.refresh(b)
    return [_booking_to_response(b) for b in rows]


@app.delete("/api/bookings/{booking_id}", response_model=MessageResponse, tags=["Bookings"],
            responses={401: {"description": "Unauthorised"},
                       403: {"description": "Forbidden"},
                       404: {"description": "Booking not found"}})
def cancel_booking(
    booking_id: int,
    current_user: UserProfile = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """
    Cancel a booking and restore the seat to available inventory.
    Past or ongoing flights cannot be cancelled.
    """
    booking = db.query(Booking).filter(Booking.id == booking_id).first()
    if not booking:
        raise HTTPException(status_code=404, detail="Booking not found")

    # Owner-only or admin RBAC enforcement (matching Tutorial 12 Part 3)
    if booking.user_id != current_user.user_id and current_user.role != "admin":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Forbidden: You can only cancel your own bookings",
        )
    if booking.status == "CANCELLED":
            return MessageResponse(message="Booking is already cancelled", status="CANCELLED")

    dep = booking.flight.departure_time if booking.flight is not None else (booking.departure_time or booking.created_at)
    arr = booking.flight.arrival_time if booking.flight is not None else booking.arrival_time
    flight_status, _, can_cancel, _ = _compute_flight_lifecycle(
        booking.status, dep, arr, bool(booking.checked_in)
    )
    if not can_cancel:
        if flight_status == "COMPLETED":
            raise HTTPException(status_code=400, detail="Cannot cancel a flight that has already completed.")
        raise HTTPException(status_code=400, detail="Cannot cancel an ongoing flight that has already departed.")

    # Saga compensation: cancel at Duffel if we have an unshared order ID
    if booking.duffel_order_id:
        shared = db.query(Booking).filter(
            Booking.duffel_order_id == booking.duffel_order_id,
            Booking.id != booking.id,
            Booking.status == "CONFIRMED",
        ).first()
        if not shared:
            ok = duffel_adapter.cancel_order(booking.duffel_order_id)
            if not ok:
                raise HTTPException(
                    status_code=502, detail="Airline cancellation failed. Booking remains confirmed."
                )

    booking.status = "CANCELLED"
    if booking.flight is not None:
        booking.flight.available_seats += 1
    db.commit()

    return MessageResponse(message="Booking cancelled successfully. Seat restored.", status="CANCELLED")


@app.post("/api/admin/reset", response_model=MessageResponse, tags=["Admin"],
          responses={401: {"description": "Unauthorised"},
                     403: {"description": "Admin required"}})
def reset_database(
    current_user: UserProfile = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Reset database and re-seed flight schedules (admin role required when auth enabled)."""
    from app.auth import DISABLE_AUTH
    if not DISABLE_AUTH and current_user.role != "admin":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Forbidden: Admin role required to reset demo schedules",
        )
    seed_database(db, force=True)
    return MessageResponse(message="Database re-seeded successfully with fresh schedules", status="SUCCESS")
