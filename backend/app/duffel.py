"""
Duffel REST v2 adapter with mock fallback, in-memory offer caching,
single-call search (`return_offers=true`), multi-passenger + round-trip
order support, and field-level airline error extraction.
"""

import os
import time
import logging
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
from typing import List, Optional, Dict, Any, Tuple

import httpx

logger = logging.getLogger(__name__)
STOCKHOLM_TZ = ZoneInfo("Europe/Stockholm")


def _now_local() -> datetime:
    return datetime.now(STOCKHOLM_TZ).replace(tzinfo=None)

DUFFEL_BASE = "https://api.duffel.com"
DUFFEL_VERSION = "v2"
OFFER_CACHE_TTL_SECONDS = 900  # 15 minutes


def _headers(token: str) -> Dict[str, str]:
    return {
        "Authorization": f"Bearer {token}",
        "Duffel-Version": DUFFEL_VERSION,
        "Content-Type": "application/json",
        "Accept": "application/json",
    }


def _slice_to_flight_dict(offer_id: str, slice_obj: Dict[str, Any], price_sek: float, idx_suffix: str = "") -> Dict[str, Any]:
    segments = slice_obj.get("segments", [{}])
    first_seg = segments[0] if segments else {}
    last_seg = segments[-1] if segments else first_seg

    dep_str = first_seg.get("departing_at", "")
    arr_str = last_seg.get("arriving_at", "")

    try:
        dep_dt = datetime.fromisoformat(dep_str)
    except (ValueError, TypeError):
        dep_dt = datetime.utcnow()

    try:
        arr_dt = datetime.fromisoformat(arr_str)
    except (ValueError, TypeError):
        arr_dt = dep_dt + timedelta(hours=2)

    origin_place = slice_obj.get("origin", {})
    dest_place = slice_obj.get("destination", {})

    origin_iata = origin_place.get("iata_code", "???")
    dest_iata = dest_place.get("iata_code", "???")
    origin_city = origin_place.get("city_name") or origin_place.get("name", origin_iata)
    dest_city = dest_place.get("city_name") or dest_place.get("name", dest_iata)

    carrier = first_seg.get("operating_carrier") or first_seg.get("marketing_carrier") or {}
    fn_number = first_seg.get("operating_carrier_flight_number") or first_seg.get("marketing_carrier_flight_number", "")
    flight_number = f"{carrier.get('iata_code', '??')}{fn_number}"

    return {
        "id": f"{offer_id}{idx_suffix}" if idx_suffix else offer_id,
        "duffel_offer_id": offer_id,
        "flight_number": flight_number,
        "origin": origin_iata,
        "origin_city": origin_city,
        "destination": dest_iata,
        "destination_city": dest_city,
        "departure_time": dep_dt,
        "arrival_time": arr_dt,
        "price_sek": round(price_sek, 2),
        "total_seats": 40,
        "available_seats": 40,
    }


def _offer_price_sek(offer: Dict[str, Any]) -> float:
    total_amount = float(offer.get("total_amount", 0))
    total_currency = offer.get("total_currency", "GBP")
    fx_to_sek = {"SEK": 1.0, "GBP": 13.4, "EUR": 11.5, "USD": 10.8}.get(total_currency, 13.4)
    return round(total_amount * fx_to_sek, 2)


def _duffel_offer_to_flight_dict(offer: Dict[str, Any]) -> Dict[str, Any]:
    slices = offer.get("slices", [])
    if not slices:
        return {}
    return _slice_to_flight_dict(offer["id"], slices[0], _offer_price_sek(offer))


def _extract_duffel_error(response: httpx.Response) -> str:
    """Turn Duffel 4xx/5xx error JSON into a clear, actionable message for the user."""
    try:
        payload = response.json()
    except Exception:
        return f"Airline service error (HTTP {response.status_code}). Please try again."

    errors = payload.get("errors") or []
    if not errors:
        return f"Airline service rejected the request (HTTP {response.status_code})."

    messages = []
    for err in errors[:3]:
        code = (err.get("code") or "").lower()
        title = err.get("title") or "Booking error"
        msg = err.get("message") or ""
        src = err.get("source")
        field = src.get("field", "") if isinstance(src, dict) else ""
        pointer = src.get("pointer", "") if isinstance(src, dict) else ""

        # Identify which passenger if pointer includes /passengers/<idx>/
        pax_prefix = ""
        if "/passengers/" in pointer:
            try:
                idx = int(pointer.split("/passengers/")[1].split("/")[0])
                pax_prefix = f"Passenger {idx + 1}: "
            except Exception:
                pass

        if code == "airline_internal":
            messages.append("This airline's test connector returned an internal error in Duffel Sandbox. Click Search Flights to refresh and pick another airline (e.g. BA, IB, LH, D8, or ZZ).")
        elif code in ("offer_expired", "offer_no_longer_available", "offer_request_already_booked") or "expired" in msg.lower():
            messages.append("This flight offer has expired or was just booked. Please click Search Flights to refresh availability.")
        elif code == "price_changed":
            messages.append("This airline's fare just updated. Please click Search Flights and try again.")
        elif field in ("given_name", "family_name") or "name" in field:
            messages.append(f"{pax_prefix}Invalid passenger name ({msg}). Use letters only, e.g. 'Darren Chai'.")
        elif "email" in code or "email" in field or "email" in msg.lower():
            messages.append(f"{pax_prefix}Invalid email address ({msg}). Use format name@example.com.")
        elif "identity" in field or "passport" in msg.lower() or "document" in field:
            messages.append(f"{pax_prefix}Invalid passport number ({msg}).")
        elif "phone" in field:
            messages.append(f"{pax_prefix}Invalid phone number ({msg}).")
        elif "born_on" in field:
            messages.append(f"{pax_prefix}Invalid date of birth ({msg}).")
        else:
            detail = f"{title}: {msg}" if msg and msg != title else (msg or title)
            messages.append(f"{pax_prefix}{detail}")

    return " ".join(messages)


class DuffelAdapter:
    """Thin wrapper over the Duffel REST API with automatic mock fallback."""

    def __init__(self):
        self.token: Optional[str] = os.environ.get("DUFFEL_API_KEY", "").strip() or None
        self._offer_cache: Dict[str, Dict[str, Any]] = {}
        if self.token:
            logger.info("DuffelAdapter: LIVE mode — calls go to Duffel sandbox API.")
        else:
            logger.info("DuffelAdapter: MOCK mode — using local seeded flight data.")

    @property
    def is_live(self) -> bool:
        return self.token is not None

    def _cache_offer(self, offer: Dict[str, Any]) -> None:
        self._offer_cache[offer["id"]] = {
            "total_amount": str(offer["total_amount"]),
            "total_currency": offer["total_currency"],
            "passenger_ids": [p["id"] for p in offer.get("passengers", [])],
            "cached_at": time.monotonic(),
        }
        # Prune old entries lazily if cache grows large
        if len(self._offer_cache) > 500:
            cutoff = time.monotonic() - OFFER_CACHE_TTL_SECONDS
            self._offer_cache = {
                k: v for k, v in self._offer_cache.items() if v["cached_at"] >= cutoff
            }

    def _get_cached_offer_meta(self, offer_id: str) -> Optional[Dict[str, Any]]:
        entry = self._offer_cache.get(offer_id)
        if not entry:
            return None
        if time.monotonic() - entry["cached_at"] > OFFER_CACHE_TTL_SECONDS:
            self._offer_cache.pop(offer_id, None)
            return None
        return entry

    def _post_offer_request(
        self,
        slices: List[Dict[str, str]],
        passenger_count: int = 1,
        max_connections: Optional[int] = 0,
    ) -> List[Dict[str, Any]]:
        body: Dict[str, Any] = {
            "data": {
                "slices": slices,
                "passengers": [{"type": "adult"} for _ in range(max(1, passenger_count))],
                "cabin_class": "economy",
            }
        }
        if max_connections is not None:
            body["data"]["max_connections"] = max_connections

        try:
            with httpx.Client(timeout=25) as client:
                r = client.post(
                    f"{DUFFEL_BASE}/air/offer_requests",
                    params={"return_offers": "true"},
                    json=body,
                    headers=_headers(self.token),
                )
                r.raise_for_status()
                offers = r.json().get("data", {}).get("offers", [])
                # In Duffel test sandbox, Travelport SK (502 airline_internal) and EW (422 offer_no_longer_available)
                # consistently fail orders. Filter them out across all slices when working carriers exist.
                def _is_broken_sandbox_offer(offer: Dict[str, Any]) -> bool:
                    broken = {"SK", "EW"}
                    if (offer.get("owner") or {}).get("iata_code") in broken:
                        return True
                    for sl in offer.get("slices") or []:
                        for seg in sl.get("segments") or []:
                            op = (seg.get("operating_carrier") or {}).get("iata_code")
                            mk = (seg.get("marketing_carrier") or {}).get("iata_code")
                            if op in broken or mk in broken:
                                return True
                    return False

                if self.token and self.token.startswith("duffel_test_") and offers:
                    working_offers = [o for o in offers if not _is_broken_sandbox_offer(o)]
                    if working_offers:
                        offers = working_offers
                for offer in offers:
                    self._cache_offer(offer)
                return offers
        except httpx.HTTPStatusError as exc:
            logger.error("Duffel offer_request error: %s — %s", exc.response.status_code, exc.response.text)
            return []
        except Exception as exc:
            logger.error("Duffel offer_request failed: %s", exc)
            return []

    # ------------------------------------------------------------------
    # One-Way Flight Search (sorted chronologically by departure_time)
    # ------------------------------------------------------------------

    def search_flights(
        self,
        origin: str,
        destination: str,
        date: str,
        passengers: int = 1,
        db=None,
    ) -> List[Dict[str, Any]]:
        if self.is_live:
            return self._live_search(origin, destination, date, passengers)
        return self._mock_search(origin, destination, date, db)

    def _live_search(self, origin: str, destination: str, date: str, passengers: int) -> List[Dict[str, Any]]:
        if not origin.strip() or not destination.strip():
            return []

        departure_date = date.strip() or datetime.utcnow().strftime("%Y-%m-%d")
        slices = [{
            "origin": origin.strip().upper(),
            "destination": destination.strip().upper(),
            "departure_date": departure_date,
        }]
        offers = self._post_offer_request(slices, passenger_count=passengers, max_connections=0)
        results = []
        for offer in offers[:40]:
            mapped = _duffel_offer_to_flight_dict(offer)
            if mapped:
                results.append(mapped)

        # Chronological departure order (earliest flight first), excluding already-departed flights
        now_local = _now_local()
        results = [f for f in results if f["departure_time"] > now_local]
        results.sort(key=lambda f: f["departure_time"])
        return results

    def _mock_search(self, origin: str, destination: str, date: str, db) -> List[Dict[str, Any]]:
        if db is None:
            return []

        from app.models import Flight
        from sqlalchemy import func as sqlfunc

        now_local = _now_local()
        query = db.query(Flight).filter(Flight.departure_time > now_local)
        if origin:
            query = query.filter(Flight.origin == origin.upper().strip())
        if destination:
            query = query.filter(Flight.destination == destination.upper().strip())
        if date:
            try:
                target_date = datetime.strptime(date, "%Y-%m-%d").date()
                query = query.filter(sqlfunc.date(Flight.departure_time) == target_date)
            except ValueError:
                pass

        flights = query.order_by(Flight.departure_time.asc()).all()
        return [
            {
                "id": f.id,
                "duffel_offer_id": None,
                "flight_number": f.flight_number,
                "origin": f.origin,
                "origin_city": f.origin_city,
                "destination": f.destination,
                "destination_city": f.destination_city,
                "departure_time": f.departure_time,
                "arrival_time": f.arrival_time,
                "price_sek": f.price_sek,
                "total_seats": f.total_seats,
                "available_seats": f.available_seats,
            }
            for f in flights
        ]

    # ------------------------------------------------------------------
    # Skyscanner-Style Combined Round-Trip Search (sorted by cheapest)
    # ------------------------------------------------------------------

    def search_roundtrip(
        self,
        origin: str,
        destination: str,
        departure_date: str,
        return_date: str,
        db=None,
    ) -> List[Dict[str, Any]]:
        if self.is_live:
            return self._live_roundtrip_search(origin, destination, departure_date, return_date)
        return self._mock_roundtrip_search(origin, destination, departure_date, return_date, db)

    def _live_roundtrip_search(
        self,
        origin: str,
        destination: str,
        departure_date: str,
        return_date: str,
    ) -> List[Dict[str, Any]]:
        if not origin.strip() or not destination.strip():
            return []

        dep = departure_date.strip() or datetime.utcnow().strftime("%Y-%m-%d")
        ret = return_date.strip() or dep
        orig_code = origin.strip().upper()
        dest_code = destination.strip().upper()

        slices = [
            {"origin": orig_code, "destination": dest_code, "departure_date": dep},
            {"origin": dest_code, "destination": orig_code, "departure_date": ret},
        ]
        offers = self._post_offer_request(slices, passenger_count=1, max_connections=0)

        results = []
        for offer in offers:
            offer_slices = offer.get("slices", [])
            if len(offer_slices) < 2:
                continue
            total_sek = _offer_price_sek(offer)
            half_sek = round(total_sek / 2.0, 2)
            out_dict = _slice_to_flight_dict(offer["id"], offer_slices[0], half_sek)
            ret_dict = _slice_to_flight_dict(offer["id"], offer_slices[1], round(total_sek - half_sek, 2))
            results.append({
                "id": offer["id"],
                "duffel_offer_id": offer["id"],
                "outbound": out_dict,
                "return_flight": ret_dict,
                "total_price_sek": total_sek,
                "available_seats": 40,
            })

        # Filter out flights whose outbound leg already departed, then sort cheapest first
        now_local = _now_local()
        results = [item for item in results if item["outbound"]["departure_time"] > now_local]
        results.sort(key=lambda item: (item["total_price_sek"], item["outbound"]["departure_time"]))
        return results[:30]

    def _mock_roundtrip_search(
        self,
        origin: str,
        destination: str,
        departure_date: str,
        return_date: str,
        db,
    ) -> List[Dict[str, Any]]:
        outbound_list = self._mock_search(origin, destination, departure_date, db)
        return_list = self._mock_search(destination, origin, return_date, db)
        if not outbound_list or not return_list:
            return []

        bundles = []
        for out_f in outbound_list:
            for ret_f in return_list:
                # If same day, ensure return leaves after outbound arrives
                if ret_f["departure_time"] <= out_f["arrival_time"]:
                    continue
                total = round(out_f["price_sek"] + ret_f["price_sek"], 2)
                bundles.append({
                    "id": f"{out_f['id']}_{ret_f['id']}",
                    "duffel_offer_id": None,
                    "outbound": out_f,
                    "return_flight": ret_f,
                    "total_price_sek": total,
                    "available_seats": min(out_f["available_seats"], ret_f["available_seats"]),
                })

        bundles.sort(key=lambda item: (item["total_price_sek"], item["outbound"]["departure_time"]))
        return bundles[:25]

    # ------------------------------------------------------------------
    # Offer lookup & Fast Multi-Passenger / Multi-Slice Order Creation
    # ------------------------------------------------------------------

    def _find_matching_group_offer(
        self,
        slices: List[Dict[str, str]],
        passenger_count: int,
        target_flight_numbers: List[str],
    ) -> Optional[Dict[str, Any]]:
        offers = self._post_offer_request(slices, passenger_count=passenger_count, max_connections=0)
        if not offers:
            return None

        # Prefer an offer matching all requested flight numbers on each slice
        for offer in offers:
            offer_slices = offer.get("slices", [])
            if len(offer_slices) != len(target_flight_numbers):
                continue
            fns = []
            for s in offer_slices:
                segs = s.get("segments", [{}])
                seg0 = segs[0] if segs else {}
                car = seg0.get("operating_carrier") or seg0.get("marketing_carrier") or {}
                num = seg0.get("operating_carrier_flight_number") or seg0.get("marketing_carrier_flight_number", "")
                fns.append(f"{car.get('iata_code', '??')}{num}")
            if fns == target_flight_numbers:
                return offer

        # Fallback: first offer on the requested route & date
        return offers[0]

    def create_order_for_group(
        self,
        offer_id: Optional[str],
        slices: List[Dict[str, str]],
        passengers: List[Dict[str, str]],
        target_flight_numbers: List[str],
        force_fresh_offer: bool = False,
    ) -> Tuple[Optional[str], Optional[str]]:
        """
        Create ONE Duffel order covering all passengers and slices in a booking.
        Returns (order_id, error_message).
        """
        if not self.is_live:
            return None, None

        pax_count = len(passengers)
        chosen_offer_id = offer_id
        offer_meta: Optional[Dict[str, Any]] = None

        try:
            with httpx.Client(timeout=25) as client:
                # If booking >1 passenger or reusing an already-ordered offer, get 1 fresh multi-pax offer
                if force_fresh_offer or pax_count > 1 or not chosen_offer_id:
                    fresh_offer = self._find_matching_group_offer(
                        slices=slices,
                        passenger_count=pax_count,
                        target_flight_numbers=target_flight_numbers,
                    )
                    if not fresh_offer:
                        return None, "Could not find live airline availability for this flight. Please click Search Flights and try again."
                    chosen_offer_id = fresh_offer["id"]
                    offer_meta = {
                        "total_amount": str(fresh_offer["total_amount"]),
                        "total_currency": fresh_offer["total_currency"],
                        "passenger_ids": [p["id"] for p in fresh_offer.get("passengers", [])],
                    }
                else:
                    offer_meta = self._get_cached_offer_meta(chosen_offer_id)
                    if not offer_meta or len(offer_meta["passenger_ids"]) != pax_count:
                        r_offer = client.get(
                            f"{DUFFEL_BASE}/air/offers/{chosen_offer_id}",
                            headers=_headers(self.token),
                        )
                        if r_offer.status_code >= 400:
                            return None, _extract_duffel_error(r_offer)
                        odata = r_offer.json()["data"]
                        offer_meta = {
                            "total_amount": str(odata["total_amount"]),
                            "total_currency": odata["total_currency"],
                            "passenger_ids": [p["id"] for p in odata.get("passengers", [])],
                        }

                def _build_order_body(sel_offer_id: str, meta: Dict[str, Any]) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
                    duffel_pax_ids = meta["passenger_ids"]
                    if len(duffel_pax_ids) < pax_count:
                        return None, "Airline offer passenger count mismatch. Please click Search Flights again."

                    passengers_body = []
                    for idx, p in enumerate(passengers):
                        parts = p["name"].strip().split(maxsplit=1)
                        given_name = parts[0] if parts else "Passenger"
                        family_name = parts[1] if len(parts) > 1 else parts[0]

                        pax_payload: Dict[str, Any] = {
                            "id": duffel_pax_ids[idx],
                            "given_name": given_name,
                            "family_name": family_name,
                            "email": p["email"].strip(),
                            "born_on": "1990-01-01",
                            "title": "mr",
                            "gender": "m",
                            "phone_number": "+46700000000",
                        }
                        passport = (p.get("passport_number") or "").strip().upper()
                        if passport:
                            pax_payload["identity_documents"] = [
                                {
                                    "type": "passport",
                                    "unique_identifier": passport,
                                    "issuing_country_code": "SE",
                                    "expires_on": "2030-01-01",
                                }
                            ]
                        passengers_body.append(pax_payload)

                    return {
                        "data": {
                            "type": "instant",
                            "selected_offers": [sel_offer_id],
                            "passengers": passengers_body,
                            "payments": [
                                {
                                    "type": "balance",
                                    "amount": meta["total_amount"],
                                    "currency": meta["total_currency"],
                                }
                            ],
                        }
                    }, None

                body, build_err = _build_order_body(chosen_offer_id, offer_meta)
                if build_err:
                    return None, build_err

                r_order = client.post(
                    f"{DUFFEL_BASE}/air/orders",
                    json=body,
                    headers=_headers(self.token),
                )

                # Automatic 1-retry resilience for sandbox price_changed or offer_request_already_booked
                if r_order.status_code == 422:
                    try:
                        err_code = ((r_order.json().get("errors") or [{}])[0].get("code") or "").lower()
                    except Exception:
                        err_code = ""

                    retried = False
                    if err_code == "price_changed":
                        r_refetch = client.get(
                            f"{DUFFEL_BASE}/air/offers/{chosen_offer_id}",
                            headers=_headers(self.token),
                        )
                        if r_refetch.status_code < 400:
                            odata = r_refetch.json()["data"]
                            offer_meta = {
                                "total_amount": str(odata["total_amount"]),
                                "total_currency": odata["total_currency"],
                                "passenger_ids": [p["id"] for p in odata.get("passengers", [])],
                            }
                            retried = True
                    elif err_code in ("offer_request_already_booked", "offer_expired", "offer_no_longer_available"):
                        fresh_offer = self._find_matching_group_offer(
                            slices=slices,
                            passenger_count=pax_count,
                            target_flight_numbers=target_flight_numbers,
                        )
                        if fresh_offer:
                            chosen_offer_id = fresh_offer["id"]
                            offer_meta = {
                                "total_amount": str(fresh_offer["total_amount"]),
                                "total_currency": fresh_offer["total_currency"],
                                "passenger_ids": [p["id"] for p in fresh_offer.get("passengers", [])],
                            }
                            retried = True

                    if retried:
                        body, build_err = _build_order_body(chosen_offer_id, offer_meta)
                        if build_err:
                            return None, build_err
                        r_order = client.post(
                            f"{DUFFEL_BASE}/air/orders",
                            json=body,
                            headers=_headers(self.token),
                        )

                if r_order.status_code >= 400:
                    err_msg = _extract_duffel_error(r_order)
                    logger.error("Duffel order creation failed (%s): %s", r_order.status_code, err_msg)
                    return None, err_msg

                order_id = r_order.json()["data"]["id"]
                logger.info("Duffel order created: %s", order_id)
                return order_id, None

        except httpx.TimeoutException:
            return None, "Airline reservation timed out while contacting Duffel. Please try again."
        except Exception as exc:
            logger.error("Duffel order creation failed: %s", exc)
            return None, f"Could not reach airline service ({exc}). Please try again."

    # ------------------------------------------------------------------
    # Order cancellation (Saga compensation step)
    # ------------------------------------------------------------------

    def cancel_order(self, order_id: str) -> bool:
        if not self.is_live or not order_id:
            return True

        try:
            with httpx.Client(timeout=25) as client:
                r_quote = client.post(
                    f"{DUFFEL_BASE}/air/order_cancellations",
                    json={"data": {"order_id": order_id}},
                    headers=_headers(self.token),
                )
                r_quote.raise_for_status()
                cancellation_id = r_quote.json()["data"]["id"]

                r_confirm = client.post(
                    f"{DUFFEL_BASE}/air/order_cancellations/{cancellation_id}/actions/confirm",
                    headers=_headers(self.token),
                    content=b"{}",
                )
                r_confirm.raise_for_status()
                logger.info("Duffel order cancelled: %s (cancellation %s)", order_id, cancellation_id)
                return True
        except httpx.HTTPStatusError as exc:
            logger.error("Duffel cancellation failed: %s — %s", exc.response.status_code, exc.response.text)
            return False
        except Exception as exc:
            logger.error("Duffel cancellation failed: %s", exc)
            return False


# Module-level singleton — imported by main.py
adapter = DuffelAdapter()
