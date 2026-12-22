"""
Duffel REST v2 adapter with persistent HTTP connection pooling, mock fallback,
in-memory offer caching, single-call search (`return_offers=true`),
multi-passenger + round-trip order support, and field-level error extraction.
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

DUFFEL_BASE = "https://api.duffel.com"
DUFFEL_VERSION = "v2"
OFFER_CACHE_TTL_SECONDS = 900  # 15 minutes
FX_TO_SEK = {"SEK": 1.0, "GBP": 13.4, "EUR": 11.5, "USD": 10.8}
BROKEN_SANDBOX_CARRIERS = {"SK", "EW"}


def _now_local() -> datetime:
    return datetime.now(STOCKHOLM_TZ).replace(tzinfo=None)


def _headers(token: str) -> Dict[str, str]:
    return {
        "Authorization": f"Bearer {token}",
        "Duffel-Version": DUFFEL_VERSION,
        "Content-Type": "application/json",
        "Accept": "application/json",
    }


def _segment_flight_number(seg: Dict[str, Any]) -> str:
    carrier = seg.get("operating_carrier") or seg.get("marketing_carrier") or {}
    num = seg.get("operating_carrier_flight_number") or seg.get("marketing_carrier_flight_number", "")
    return f"{carrier.get('iata_code', '??')}{num}"


def _offer_slice_flight_numbers(offer: Dict[str, Any]) -> List[str]:
    result = []
    for sl in offer.get("slices") or []:
        segs = sl.get("segments") or [{}]
        result.append(_segment_flight_number(segs[0] if segs else {}))
    return result


def _is_broken_sandbox_offer(offer: Dict[str, Any]) -> bool:
    if (offer.get("owner") or {}).get("iata_code") in BROKEN_SANDBOX_CARRIERS:
        return True
    for sl in offer.get("slices") or []:
        for seg in sl.get("segments") or []:
            op = (seg.get("operating_carrier") or {}).get("iata_code")
            mk = (seg.get("marketing_carrier") or {}).get("iata_code")
            if op in BROKEN_SANDBOX_CARRIERS or mk in BROKEN_SANDBOX_CARRIERS:
                return True
    return False


def _slice_to_flight_dict(offer_id: str, slice_obj: Dict[str, Any], price_sek: float) -> Dict[str, Any]:
    segments = slice_obj.get("segments") or [{}]
    first_seg = segments[0]
    last_seg = segments[-1]

    now_local = _now_local()
    try:
        dep_dt = datetime.fromisoformat(first_seg.get("departing_at", ""))
    except (ValueError, TypeError):
        dep_dt = now_local

    try:
        arr_dt = datetime.fromisoformat(last_seg.get("arriving_at", ""))
    except (ValueError, TypeError):
        arr_dt = dep_dt + timedelta(hours=2)

    origin_place = slice_obj.get("origin") or {}
    dest_place = slice_obj.get("destination") or {}
    origin_iata = origin_place.get("iata_code", "???")
    dest_iata = dest_place.get("iata_code", "???")

    return {
        "id": offer_id,
        "duffel_offer_id": offer_id,
        "flight_number": _segment_flight_number(first_seg),
        "origin": origin_iata,
        "origin_city": origin_place.get("city_name") or origin_place.get("name", origin_iata),
        "destination": dest_iata,
        "destination_city": dest_place.get("city_name") or dest_place.get("name", dest_iata),
        "departure_time": dep_dt,
        "arrival_time": arr_dt,
        "price_sek": round(price_sek, 2),
        "total_seats": 40,
        "available_seats": 40,
    }


def _offer_price_sek(offer: Dict[str, Any]) -> float:
    total_amount = float(offer.get("total_amount", 0))
    total_currency = offer.get("total_currency", "GBP")
    return round(total_amount * FX_TO_SEK.get(total_currency, 13.4), 2)


def _extract_offer_meta(offer_obj: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "total_amount": str(offer_obj["total_amount"]),
        "total_currency": offer_obj["total_currency"],
        "passenger_ids": [p["id"] for p in offer_obj.get("passengers", [])],
        "cached_at": time.monotonic(),
    }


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
    """Thin wrapper over the Duffel REST API with HTTP connection pooling & mock fallback."""

    def __init__(self):
        self.token: Optional[str] = os.environ.get("DUFFEL_API_KEY", "").strip() or None
        self._offer_cache: Dict[str, Dict[str, Any]] = {}
        self._client: Optional[httpx.Client] = None
        if self.token:
            self._client = httpx.Client(
                base_url=DUFFEL_BASE,
                timeout=20.0,
                limits=httpx.Limits(max_keepalive_connections=10, max_connections=20),
                headers=_headers(self.token),
            )
            logger.info("DuffelAdapter: LIVE mode — calls go to Duffel sandbox API.")
        else:
            logger.info("DuffelAdapter: MOCK mode — using local seeded flight data.")

    @property
    def is_live(self) -> bool:
        return self.token is not None and self._client is not None

    def _cache_offer(self, offer: Dict[str, Any]) -> None:
        self._offer_cache[offer["id"]] = _extract_offer_meta(offer)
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
        if not self._client:
            return []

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
            r = self._client.post(
                "/air/offer_requests",
                params={"return_offers": "true"},
                json=body,
            )
            r.raise_for_status()
            offers = r.json().get("data", {}).get("offers", [])
            if self.token and self.token.startswith("duffel_test_") and offers:
                working = [o for o in offers if not _is_broken_sandbox_offer(o)]
                if working:
                    offers = working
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

        now_local = _now_local()
        departure_date = date.strip() or now_local.strftime("%Y-%m-%d")
        slices = [{
            "origin": origin.strip().upper(),
            "destination": destination.strip().upper(),
            "departure_date": departure_date,
        }]
        offers = self._post_offer_request(slices, passenger_count=passengers, max_connections=0)

        results = []
        for offer in offers[:40]:
            offer_slices = offer.get("slices") or []
            if not offer_slices:
                continue
            mapped = _slice_to_flight_dict(offer["id"], offer_slices[0], _offer_price_sek(offer))
            if mapped["departure_time"] > now_local:
                self._cache_offer(offer)
                results.append(mapped)

        results.sort(key=lambda f: f["departure_time"])
        return results

    def _mock_search(self, origin: str, destination: str, date: str, db) -> List[Dict[str, Any]]:
        if db is None:
            return []

        from app.models import Flight
        from sqlalchemy import func as sqlfunc

        query = db.query(Flight).filter(Flight.departure_time > _now_local())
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

        now_local = _now_local()
        dep = departure_date.strip() or now_local.strftime("%Y-%m-%d")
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
            offer_slices = offer.get("slices") or []
            if len(offer_slices) < 2:
                continue
            total_sek = _offer_price_sek(offer)
            half_sek = round(total_sek / 2.0, 2)
            out_dict = _slice_to_flight_dict(offer["id"], offer_slices[0], half_sek)
            if out_dict["departure_time"] <= now_local:
                continue
            ret_dict = _slice_to_flight_dict(offer["id"], offer_slices[1], round(total_sek - half_sek, 2))
            results.append({
                "id": offer["id"],
                "duffel_offer_id": offer["id"],
                "outbound": out_dict,
                "return_flight": ret_dict,
                "total_price_sek": total_sek,
                "available_seats": 40,
                "_raw_offer": offer,
            })

        results.sort(key=lambda item: (item["total_price_sek"], item["outbound"]["departure_time"]))
        trimmed = results[:30]
        for item in trimmed:
            self._cache_offer(item.pop("_raw_offer"))
        return trimmed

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
                if ret_f["departure_time"] <= out_f["arrival_time"]:
                    continue
                bundles.append({
                    "id": f"{out_f['id']}_{ret_f['id']}",
                    "duffel_offer_id": None,
                    "outbound": out_f,
                    "return_flight": ret_f,
                    "total_price_sek": round(out_f["price_sek"] + ret_f["price_sek"], 2),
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

        for offer in offers:
            if _offer_slice_flight_numbers(offer) == target_flight_numbers:
                return offer
        return offers[0]

    @staticmethod
    def _build_order_body(
        sel_offer_id: str,
        meta: Dict[str, Any],
        passengers: List[Dict[str, str]],
    ) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
        duffel_pax_ids = meta["passenger_ids"]
        if len(duffel_pax_ids) < len(passengers):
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
        if not self.is_live or not self._client:
            return None, None

        pax_count = len(passengers)
        chosen_offer_id = offer_id
        offer_meta: Optional[Dict[str, Any]] = None

        try:
            if force_fresh_offer or pax_count > 1 or not chosen_offer_id:
                fresh_offer = self._find_matching_group_offer(
                    slices=slices,
                    passenger_count=pax_count,
                    target_flight_numbers=target_flight_numbers,
                )
                if not fresh_offer:
                    return None, "Could not find live airline availability for this flight. Please click Search Flights and try again."
                chosen_offer_id = fresh_offer["id"]
                offer_meta = _extract_offer_meta(fresh_offer)
            else:
                offer_meta = self._get_cached_offer_meta(chosen_offer_id)
                if not offer_meta or len(offer_meta["passenger_ids"]) != pax_count:
                    r_offer = self._client.get(f"/air/offers/{chosen_offer_id}")
                    if r_offer.status_code >= 400:
                        return None, _extract_duffel_error(r_offer)
                    offer_meta = _extract_offer_meta(r_offer.json()["data"])

            body, build_err = self._build_order_body(chosen_offer_id, offer_meta, passengers)
            if build_err:
                return None, build_err

            r_order = self._client.post("/air/orders", json=body)

            # 1-retry resilience for sandbox price_changed or offer_request_already_booked
            if r_order.status_code == 422:
                try:
                    err_code = ((r_order.json().get("errors") or [{}])[0].get("code") or "").lower()
                except Exception:
                    err_code = ""

                retried = False
                if err_code == "price_changed":
                    r_refetch = self._client.get(f"/air/offers/{chosen_offer_id}")
                    if r_refetch.status_code < 400:
                        offer_meta = _extract_offer_meta(r_refetch.json()["data"])
                        retried = True
                elif err_code in ("offer_request_already_booked", "offer_expired", "offer_no_longer_available"):
                    fresh_offer = self._find_matching_group_offer(
                        slices=slices,
                        passenger_count=pax_count,
                        target_flight_numbers=target_flight_numbers,
                    )
                    if fresh_offer:
                        chosen_offer_id = fresh_offer["id"]
                        offer_meta = _extract_offer_meta(fresh_offer)
                        retried = True

                if retried:
                    body, build_err = self._build_order_body(chosen_offer_id, offer_meta, passengers)
                    if build_err:
                        return None, build_err
                    r_order = self._client.post("/air/orders", json=body)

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
        if not self.is_live or not self._client or not order_id:
            return True

        try:
            r_quote = self._client.post(
                "/air/order_cancellations",
                json={"data": {"order_id": order_id}},
            )
            r_quote.raise_for_status()
            cancellation_id = r_quote.json()["data"]["id"]

            r_confirm = self._client.post(
                f"/air/order_cancellations/{cancellation_id}/actions/confirm",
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
