from datetime import datetime
from typing import List, Optional
from pydantic import BaseModel

class FlightBase(BaseModel):
    flight_number: str
    origin: str
    origin_city: str
    destination: str
    destination_city: str
    departure_time: datetime
    arrival_time: datetime
    price_sek: float
    total_seats: int
    available_seats: int

class FlightResponse(FlightBase):
    id: int | str
    duffel_offer_id: Optional[str] = None

    class Config:
        from_attributes = True

class FlightDetailResponse(FlightResponse):
    booked_seats: List[str] = []
    all_seats: List[str] = []


class RoundTripOfferResponse(BaseModel):
    id: str
    duffel_offer_id: Optional[str] = None
    outbound: FlightResponse
    return_flight: FlightResponse
    total_price_sek: float
    available_seats: int

class BookingCreateRequest(BaseModel):
    flight_id: int | str
    passenger_name: str
    passenger_email: str
    passport_number: str
    seat_number: str
    duffel_offer_id: Optional[str] = None   # supplied by frontend when in live Duffel mode
    flight_number: Optional[str] = None
    origin: Optional[str] = None
    destination: Optional[str] = None
    departure_time: Optional[datetime] = None
    arrival_time: Optional[datetime] = None
    trip_type: Optional[str] = "ONE-WAY"


class BatchBookingPassenger(BaseModel):
    passenger_name: str
    passenger_email: str
    passport_number: str
    seat_number: str


class BatchBookingLeg(BaseModel):
    flight_id: int | str
    duffel_offer_id: Optional[str] = None
    flight_number: Optional[str] = None
    origin: Optional[str] = None
    destination: Optional[str] = None
    departure_time: Optional[datetime] = None
    arrival_time: Optional[datetime] = None
    trip_type: str = "ONE-WAY"
    passengers: List[BatchBookingPassenger]


class BatchBookingCreateRequest(BaseModel):
    legs: List[BatchBookingLeg]


class CheckInLookupRequest(BaseModel):
    booking_ref: Optional[str] = None
    flight_number: Optional[str] = None
    last_name: str


class CheckInConfirmRequest(BaseModel):
    booking_ref: Optional[str] = None
    flight_number: Optional[str] = None
    last_name: str
    booking_ids: Optional[List[int]] = None


class BookingResponse(BaseModel):
    id: int
    booking_ref: str
    flight_id: Optional[int] = None
    flight_number: str
    origin: str
    destination: str
    departure_time: datetime
    arrival_time: Optional[datetime] = None
    trip_type: Optional[str] = "ONE-WAY"
    passenger_name: str
    passenger_email: str
    passport_number: Optional[str] = None
    seat_number: str
    status: str
    checked_in: bool = False
    checked_in_at: Optional[datetime] = None
    flight_status: str = "SCHEDULED"     # SCHEDULED, CHECKIN_OPEN, ONGOING, COMPLETED, CANCELLED, FAILED
    can_checkin: bool = False
    can_cancel: bool = True
    checkin_opens_at: Optional[datetime] = None
    created_at: datetime
    duffel_offer_id: Optional[str] = None
    duffel_order_id: Optional[str] = None

    class Config:
        from_attributes = True

class UserProfile(BaseModel):
    user_id: str
    name: str
    email: str
    role: str

class MessageResponse(BaseModel):
    message: str
    status: str
