import React, { useState, useEffect, useCallback } from 'react';
import Keycloak from 'keycloak-js';
import { keycloakConfig } from './keycloak-config';

// Singleton Keycloak instance outside component to survive React StrictMode re-renders
let keycloakInstance = null;
let keycloakInitPromise = null;

const getKeycloak = () => {
  if (!keycloakInstance) {
    keycloakInstance = new Keycloak(keycloakConfig);
  }
  return keycloakInstance;
};

const getAccessToken = async () => {
  const kc = getKeycloak();
  await kc.updateToken(30);
  return kc.token;
};

const authFetch = async (url, options = {}) => {
  const token = await getAccessToken();
  return fetch(url, {
    ...options,
    headers: {
      ...options.headers,
      Authorization: `Bearer ${token}`,
    },
  });
};

// Known airports shown as datalist suggestions; user can also type any IATA code
const AIRPORTS = [
  { code: 'ARN', label: 'ARN - Stockholm Arlanda' },
  { code: 'LHR', label: 'LHR - London Heathrow' },
  { code: 'CDG', label: 'CDG - Paris Charles de Gaulle' },
  { code: 'BER', label: 'BER - Berlin Brandenburg' },
  { code: 'AMS', label: 'AMS - Amsterdam Schiphol' },
  { code: 'BCN', label: 'BCN - Barcelona El Prat' },
  { code: 'FCO', label: 'FCO - Rome Fiumicino' },
  { code: 'LLA', label: 'LLA - Luleå Kallax' },
];

const addDaysIso = (dateStr, days) => {
  const base = dateStr ? new Date(`${dateStr}T00:00:00`) : new Date();
  base.setDate(base.getDate() + days);
  return base.toISOString().split('T')[0];
};

const sameFlight = (flight, booking) => {
  if (!flight || !booking) return false;
  if (booking.flight_id != null && String(flight.id) === String(booking.flight_id)) {
    return true;
  }
  if (flight.duffel_offer_id && booking.duffel_offer_id && flight.duffel_offer_id === booking.duffel_offer_id) {
    return true;
  }
  return (
    Boolean(flight.flight_number) &&
    flight.flight_number === booking.flight_number &&
    flight.origin === booking.origin &&
    flight.destination === booking.destination &&
    String(flight.departure_time).slice(0, 16) === String(booking.departure_time).slice(0, 16)
  );
};

export default function App() {
  const todayIso = new Date().toISOString().split('T')[0];

  const [authenticated, setAuthenticated] = useState(false);
  const [authLoading, setAuthLoading] = useState(true);
  const [authError, setAuthError] = useState(null);

  // Search state (One-Way vs Round-Trip)
  const [tripType, setTripType] = useState('one-way'); // 'one-way' | 'round-trip'
  const [searchOrigin, setSearchOrigin] = useState('');
  const [searchDest, setSearchDest] = useState('');
  const [searchDate, setSearchDate] = useState(todayIso);
  const [returnDate, setReturnDate] = useState(addDaysIso(todayIso, 3));

  const [flights, setFlights] = useState([]);
  const [roundTripOffers, setRoundTripOffers] = useState([]);
  const [loading, setLoading] = useState(false);

  // Selected flights for booking modal
  const [selectedOutbound, setSelectedOutbound] = useState(null);
  const [selectedReturn, setSelectedReturn] = useState(null);
  const [modalOpen, setModalOpen] = useState(false);
  const [modalError, setModalError] = useState(null);
  const [activeLeg, setActiveLeg] = useState('outbound'); // 'outbound' | 'return'
  const [outboundDetails, setOutboundDetails] = useState(null);
  const [returnDetails, setReturnDetails] = useState(null);

  // Multi-passenger state (booking for yourself and/or friends)
  const [passengers, setPassengers] = useState([
    { name: '', email: '', passport: '', outboundSeat: '', returnSeat: '' },
  ]);
  const [activePassengerIdx, setActivePassengerIdx] = useState(0);
  const [submitting, setSubmitting] = useState(false);

  const [activePage, setActivePage] = useState('flights'); // 'flights' | 'checkin'
  const [checkinRef, setCheckinRef] = useState('');
  const [checkinLastName, setCheckinLastName] = useState('');
  const [checkinResults, setCheckinResults] = useState(null);
  const [checkinLoading, setCheckinLoading] = useState(false);
  const [checkinConfirming, setCheckinConfirming] = useState(false);

  const [myBookings, setMyBookings] = useState([]);
  const [showMyBookings, setShowMyBookings] = useState(false);
  const [currentUser, setCurrentUser] = useState({ name: 'Passenger', email: '', role: 'passenger' });
  const [toast, setToast] = useState(null);

  const showToast = (message, type = 'success') => {
    setToast({ message, type });
    setTimeout(() => setToast(null), 5000);
  };

  // Keep returnDate >= searchDate
  const handleDepartureDateChange = (val) => {
    setSearchDate(val);
    if (returnDate < val) {
      setReturnDate(addDaysIso(val, 2));
    }
  };

  // Fetch flights (one-way sorted chronologically, or Skyscanner-style round-trip sorted by cheapest)
  const loadFlights = useCallback(async () => {
    setLoading(true);
    try {
      const orig = searchOrigin.toUpperCase().trim();
      const dest = searchDest.toUpperCase().trim();

      if (tripType === 'round-trip') {
        if (!orig || !dest) {
          setRoundTripOffers([]);
          setLoading(false);
          return;
        }
        const params = new URLSearchParams({
          origin: orig,
          destination: dest,
          date: searchDate,
          return_date: returnDate,
        });
        const res = await authFetch(`/api/flights/roundtrip?${params.toString()}`);
        if (!res.ok) throw new Error('Failed to fetch round-trip deals');
        const data = await res.json();
        setRoundTripOffers(data);
        setFlights([]);
      } else {
        const outParams = new URLSearchParams();
        if (orig) outParams.append('origin', orig);
        if (dest) outParams.append('destination', dest);
        if (searchDate) outParams.append('date', searchDate);
        const res = await authFetch(`/api/flights?${outParams.toString()}`);
        if (!res.ok) throw new Error('Failed to fetch flights');
        const data = await res.json();
        setFlights(data);
        setRoundTripOffers([]);
      }
    } catch (err) {
      showToast('Error loading flights: ' + err.message, 'error');
    } finally {
      setLoading(false);
    }
  }, [tripType, searchOrigin, searchDest, searchDate, returnDate]);

  // Fetch bookings for authenticated user
  const loadMyBookings = useCallback(async () => {
    try {
      const res = await authFetch('/api/bookings/my');
      if (res.ok) {
        const data = await res.json();
        setMyBookings(data);
      }
    } catch (err) {
      console.error(err);
    }
  }, []);

  // Initialize Keycloak SSO (PKCE S256)
  useEffect(() => {
    const kc = getKeycloak();
    let active = true;

    if (!keycloakInitPromise) {
      keycloakInitPromise = kc.init({
        onLoad: 'login-required',
        checkLoginIframe: false,
        pkceMethod: 'S256',
      });
    }

    keycloakInitPromise
      .then((isAuth) => {
        if (!active) return;
        setAuthenticated(isAuth);
        setAuthLoading(false);

        if (isAuth) {
          authFetch('/api/me')
            .then((res) => (res.ok ? res.json() : null))
            .then((user) => {
              if (!active || !user) return;
              setCurrentUser(user);
            })
            .catch(() => {});

          loadMyBookings();
        }
      })
      .catch((err) => {
        if (!active) return;
        console.error('Keycloak init failed:', err);
        setAuthError('Could not connect to Keycloak authentication server.');
        setAuthLoading(false);
      });

    const refreshInterval = setInterval(() => {
      kc.updateToken(70).catch(() => {
        console.error('Token refresh failed');
      });
    }, 60000);

    return () => {
      active = false;
      clearInterval(refreshInterval);
    };
  }, []);

  useEffect(() => {
    if (authenticated) {
      loadFlights();
    }
  }, [authenticated, tripType]);

  const fetchFlightDetails = async (flight) => {
    const q = new URLSearchParams();
    if (flight.flight_number) q.append('flight_number', flight.flight_number);
    if (flight.origin) q.append('origin', flight.origin);
    if (flight.destination) q.append('destination', flight.destination);
    if (flight.departure_time) q.append('departure_time', flight.departure_time);
    const res = await authFetch(`/api/flights/${flight.id}?${q.toString()}`);
    if (!res.ok) throw new Error('Could not fetch flight seat map');
    return res.json();
  };

  // REQ2: Automatically refresh seat availability every 5 seconds
  useEffect(() => {
    if (!modalOpen || !selectedOutbound) return;

    let active = true;
    let refreshing = false;

    const interval = setInterval(async () => {
      if (refreshing) return;
      refreshing = true;

      try {
        const details = await fetchFlightDetails(selectedOutbound);
        if (active) setOutboundDetails(details);

        if (selectedReturn) {
          const details = await fetchFlightDetails(selectedReturn);
          if (active) setReturnDetails(details);
        }
      } catch (err) {
        console.error('Seat refresh failed:', err);
      } finally {
        refreshing = false;
      }
    }, 5000);

    return () => {
      active = false;
      clearInterval(interval);
    };
  }, [modalOpen, selectedOutbound, selectedReturn]);

  // Check if the current signed-in user already holds a confirmed seat on a flight
  const getUserOwnBookingOnFlight = (flight) => {
    if (!flight) return null;
    const myEmail = (currentUser.email || '').trim().toLowerCase();
    const myName = (currentUser.name || '').trim().toLowerCase();
    return myBookings.find(
      (b) =>
        b.status === 'CONFIRMED' &&
        sameFlight(flight, b) &&
        ((myEmail && b.passenger_email.trim().toLowerCase() === myEmail) ||
          (myName && b.passenger_name.trim().toLowerCase() === myName))
    ) || null;
  };

  const getActiveBookingsCountOnFlight = (flight) => {
    if (!flight) return 0;
    return myBookings.filter((b) => b.status === 'CONFIRMED' && sameFlight(flight, b)).length;
  };

  // Open Seat & Passenger modal for 1 leg (one-way) or 2 legs (round-trip)
  const openBookingModal = async (outboundFlight, returnFlight = null) => {
    setSelectedOutbound(outboundFlight);
    setSelectedReturn(returnFlight);
    setActiveLeg('outbound');
    setActivePassengerIdx(0);
    setModalError(null);
    setOutboundDetails(null);
    setReturnDetails(null);

    const alreadyBookedOutbound = getUserOwnBookingOnFlight(outboundFlight);
    const alreadyBookedReturn = returnFlight ? getUserOwnBookingOnFlight(returnFlight) : null;
    const userAlreadyBooked = Boolean(alreadyBookedOutbound || alreadyBookedReturn);

    // If user already holds a seat on this flight, start with blank friend fields so they don't accidentally re-book themselves
    setPassengers([
      userAlreadyBooked
        ? { name: '', email: '', passport: '', outboundSeat: '', returnSeat: '' }
        : { name: currentUser.name || '', email: currentUser.email || '', passport: '', outboundSeat: '', returnSeat: '' },
    ]);
    setModalOpen(true);

    try {
      const promises = [fetchFlightDetails(outboundFlight)];
      if (returnFlight) promises.push(fetchFlightDetails(returnFlight));
      const [outDet, retDet] = await Promise.all(promises);
      setOutboundDetails(outDet);
      if (retDet) setReturnDetails(retDet);
    } catch (err) {
      showToast(err.message, 'error');
    }
  };

  const handleCloseModal = () => {
    setModalOpen(false);
    setModalError(null);
    setSelectedOutbound(null);
    setSelectedReturn(null);
  };

  const handleAddPassenger = () => {
    const nextIdx = passengers.length;
    setPassengers((prev) => [...prev, { name: '', email: '', passport: '', outboundSeat: '', returnSeat: '' }]);
    setActivePassengerIdx(nextIdx);
  };

  const handleRemovePassenger = (idx) => {
    if (passengers.length <= 1) return;
    setPassengers((prev) => prev.filter((_, i) => i !== idx));
    setActivePassengerIdx((prevIdx) => Math.max(0, prevIdx >= idx ? prevIdx - 1 : prevIdx));
  };

  const handlePassengerField = (idx, field, value) => {
    setModalError(null);
    setPassengers((prev) =>
      prev.map((p, i) => (i === idx ? { ...p, [field]: value } : p))
    );
  };

  const handleSeatClick = (seatId) => {
    const seatKey = activeLeg === 'return' ? 'returnSeat' : 'outboundSeat';
    setPassengers((prev) => {
      const updated = prev.map((p, i) => {
        if (i === activePassengerIdx) {
          return { ...p, [seatKey]: seatId };
        }
        return p;
      });
      // Advance focus to next passenger missing a seat on the active leg
      const nextMissing = updated.findIndex((p, i) => i !== activePassengerIdx && !p[seatKey]);
      if (nextMissing !== -1) {
        setActivePassengerIdx(nextMissing);
      }
      return updated;
    });
  };

  // Submit batch booking (handles single/multi-passenger AND one-way/round-trip)
  const handleConfirmBooking = async (e) => {
    e.preventDefault();
    setModalError(null);

    const nameRegex = /^[A-Za-zÀ-ÖØ-öø-ÿ][A-Za-zÀ-ÖØ-öø-ÿ' -]{1,79}$/;
    const emailRegex = /^[^@\s]+@[^@\s]+\.[A-Za-z]{2,}$/;
    const passportRegex = /^[A-Z0-9]{5,20}$/;

    for (let i = 0; i < passengers.length; i++) {
      const p = passengers[i];
      const cleanName = p.name.trim();
      const cleanEmail = p.email.trim();
      const cleanPassport = p.passport.replace(/[\s-]+/g, '').toUpperCase();

      if (!nameRegex.test(cleanName)) {
        const msg = `Passenger ${i + 1}: Invalid name '${cleanName || '(empty)'}'. Enter letters only (e.g. Darren Chai).`;
        setModalError(msg);
        showToast(msg, 'error');
        return;
      }
      if (!emailRegex.test(cleanEmail)) {
        const msg = `Passenger ${i + 1} (${cleanName}): Invalid email '${cleanEmail}'. Use format name@example.com.`;
        setModalError(msg);
        showToast(msg, 'error');
        return;
      }
      if (!passportRegex.test(cleanPassport)) {
        const msg = `Passenger ${i + 1} (${cleanName}): Invalid passport number. Enter 5–20 letters/numbers (e.g. A12345678).`;
        setModalError(msg);
        showToast(msg, 'error');
        return;
      }
      if (!p.outboundSeat) {
        setActiveLeg('outbound');
        setActivePassengerIdx(i);
        const msg = `Please select an outbound seat for ${cleanName}.`;
        setModalError(msg);
        showToast(msg, 'error');
        return;
      }
      if (selectedReturn && !p.returnSeat) {
        setActiveLeg('return');
        setActivePassengerIdx(i);
        const msg = `Please select a return seat for ${cleanName}.`;
        setModalError(msg);
        showToast(msg, 'error');
        return;
      }
    }

    const legs = [
      {
        flight_id: selectedOutbound.id,
        duffel_offer_id:
          selectedOutbound.duffel_offer_id ||
          (typeof selectedOutbound.id === 'string' ? selectedOutbound.id : null),
        flight_number: selectedOutbound.flight_number,
        origin: selectedOutbound.origin,
        destination: selectedOutbound.destination,
        departure_time: selectedOutbound.departure_time,
        arrival_time: selectedOutbound.arrival_time,
        trip_type: selectedReturn ? 'OUTBOUND' : 'ONE-WAY',
        passengers: passengers.map((p) => ({
          passenger_name: p.name.trim(),
          passenger_email: p.email.trim(),
          passport_number: p.passport.trim().toUpperCase(),
          seat_number: p.outboundSeat,
        })),
      },
    ];

    if (selectedReturn) {
      legs.push({
        flight_id: selectedReturn.id,
        duffel_offer_id:
          selectedReturn.duffel_offer_id ||
          (typeof selectedReturn.id === 'string' ? selectedReturn.id : null),
        flight_number: selectedReturn.flight_number,
        origin: selectedReturn.origin,
        destination: selectedReturn.destination,
        departure_time: selectedReturn.departure_time,
        arrival_time: selectedReturn.arrival_time,
        trip_type: 'RETURN',
        passengers: passengers.map((p) => ({
          passenger_name: p.name.trim(),
          passenger_email: p.email.trim(),
          passport_number: p.passport.trim().toUpperCase(),
          seat_number: p.returnSeat,
        })),
      });
    }

    setSubmitting(true);
    try {
      const res = await authFetch('/api/bookings/batch', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ legs }),
      });

      const data = await res.json();

      if (res.status === 409) {
        setModalError(data.detail);
        showToast(`⚠️ ${data.detail}`, 'error');
        // Refresh seat maps so newly taken seats immediately gray out
        const [outDet, retDet] = await Promise.all([
          fetchFlightDetails(selectedOutbound),
          selectedReturn ? fetchFlightDetails(selectedReturn) : Promise.resolve(null),
        ]);
        setOutboundDetails(outDet);
        if (retDet) setReturnDetails(retDet);
        // Clear any selected seat that was just claimed by another passenger
        setPassengers((prev) => prev.map((p) => ({
          ...p,
          outboundSeat: outDet?.booked_seats.includes(p.outboundSeat) ? '' : p.outboundSeat,
          returnSeat: retDet?.booked_seats.includes(p.returnSeat) ? '' : p.returnSeat,
        })));
        return;
      }

      if (!res.ok) {
        const errMsg = Array.isArray(data.detail)
          ? data.detail.map((err) => `${err.loc?.slice(-1)[0] || 'field'}: ${err.msg}`).join(', ')
          : (typeof data.detail === 'string' ? data.detail : JSON.stringify(data.detail || 'Booking failed'));
        throw new Error(errMsg);
      }

      const sharedRef = data[0]?.booking_ref;
      showToast(`🎉 Booking Confirmed! Reference: ${sharedRef} (${data.length} ticket${data.length > 1 ? 's' : ''})`, 'success');
      setModalOpen(false);
      setModalError(null);
      setSelectedOutbound(null);
      setSelectedReturn(null);
      await Promise.all([loadMyBookings(), loadFlights()]);
    } catch (err) {
      setModalError(err.message);
      showToast(err.message, 'error');
    } finally {
      setSubmitting(false);
    }
  };

  // Online Check-In Lookup & Confirm (by Booking Reference OR Flight Number + Last Name)
  const buildCheckinQuery = (inputVal) => {
    const cleaned = (inputVal || '').trim().toUpperCase();
    if (!cleaned) return {};
    if (cleaned.startsWith('BK-')) {
      return { booking_ref: cleaned, flight_number: null };
    }
    return { booking_ref: null, flight_number: cleaned };
  };

  const performCheckinLookup = async (refOrFlightInput, lastNameInput) => {
    const cleaned = refOrFlightInput.trim().toUpperCase();
    const lname = lastNameInput.trim();
    if (!cleaned || !lname) {
      showToast('Enter a Booking Reference or Flight Number, plus Passenger Last Name.', 'error');
      return;
    }
    setCheckinLoading(true);
    try {
      const res = await authFetch('/api/checkin/lookup', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ ...buildCheckinQuery(cleaned), last_name: lname }),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || 'Booking not found');
      setCheckinResults(data);
    } catch (err) {
      setCheckinResults(null);
      showToast(err.message, 'error');
    } finally {
      setCheckinLoading(false);
    }
  };

  const handleCheckinLookupSubmit = (e) => {
    e.preventDefault();
    performCheckinLookup(checkinRef, checkinLastName);
  };

  const handleConfirmCheckin = async (bookingIds = null) => {
    setCheckinConfirming(true);
    try {
      const queryFields = checkinResults?.[0]?.booking_ref
        ? { booking_ref: checkinResults[0].booking_ref, flight_number: null }
        : buildCheckinQuery(checkinRef);
      const res = await authFetch('/api/checkin/confirm', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          ...queryFields,
          last_name: checkinLastName.trim(),
          booking_ids: bookingIds,
        }),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || 'Check-in failed');
      setCheckinResults(data);
      showToast('✓ Check-in completed! Your boarding passes are ready.', 'success');
      loadMyBookings();
    } catch (err) {
      showToast(err.message, 'error');
    } finally {
      setCheckinConfirming(false);
    }
  };

  const handleGoToCheckinFromBundle = (bookingRef, samplePassengerName) => {
    const parts = (samplePassengerName || '').trim().split(/\s+/);
    const lastName = parts.length > 0 ? parts[parts.length - 1] : '';
    setCheckinRef(bookingRef);
    setCheckinLastName(lastName);
    setShowMyBookings(false);
    setActivePage('checkin');
    if (bookingRef && lastName) {
      performCheckinLookup(bookingRef, lastName);
    }
  };

  // Cancel booking
  const handleCancelBooking = async (bookingId) => {
    if (!confirm('Are you sure you want to cancel this reservation? Seat will be released.')) return;
    try {
      const res = await authFetch(`/api/bookings/${bookingId}`, { method: 'DELETE' });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || 'Cancellation failed');
      showToast('Booking cancelled. Seat inventory restored.', 'success');
      await Promise.all([loadMyBookings(), loadFlights()]);
    } catch (err) {
      showToast(err.message, 'error');
    }
  };

  // Admin reset (RBAC-protected on backend)
  const handleResetDemo = async () => {
    try {
      const res = await authFetch('/api/admin/reset', { method: 'POST' });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || 'Reset failed');
      showToast('Demo reset: Schedules restored to fresh state.', 'success');
      await Promise.all([loadFlights(), loadMyBookings()]);
    } catch (err) {
      showToast(err.message, 'error');
    }
  };

  const handleLogout = () => {
    getKeycloak().logout({ redirectUri: window.location.origin });
  };

  // Format times & dates clearly
  const formatTime = (isoString) => {
    if (!isoString) return '--:--';
    const d = new Date(isoString);
    return d.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
  };

  const formatDate = (isoString) => {
    if (!isoString) return '';
    const d = new Date(isoString);
    return d.toLocaleDateString([], { weekday: 'short', day: '2-digit', month: 'short', year: 'numeric' });
  };

  const priceLabel = (flight) => `${flight.price_sek} SEK`;

  const getFlightLifecycleBadge = (b) => {
    const st = b.flight_status || b.status;
    if (st === 'CANCELLED') {
      return { label: 'CANCELLED', bg: '#fee2e2', color: '#dc2626', border: '#dc2626' };
    }
    if (st === 'COMPLETED') {
      return { label: 'COMPLETED ✓', bg: '#f1f5f9', color: '#475569', border: '#94a3b8' };
    }
    if (st === 'ONGOING') {
      return { label: 'IN FLIGHT (ONGOING) ✈️', bg: '#e0e7ff', color: '#3730a3', border: '#4f46e5' };
    }
    if (b.checked_in) {
      return { label: 'CHECKED IN ✓', bg: '#dcfce7', color: '#15803d', border: '#16a34a' };
    }
    if (st === 'CHECKIN_OPEN') {
      return { label: 'CHECK-IN OPEN', bg: '#fef3c7', color: '#b45309', border: '#2563eb' };
    }
    return { label: 'SCHEDULED', bg: '#e0f2fe', color: '#0369a1', border: '#2563eb' };
  };

  const renderFlightCard = (flight, mode = 'one-way') => {
    const ownBooking = getUserOwnBookingOnFlight(flight);
    const totalMyGroupBookings = getActiveBookingsCountOnFlight(flight);
    const isSelectedOut = mode === 'round-out' && selectedOutbound?.id === flight.id;
    const isSelectedRet = mode === 'round-ret' && selectedReturn?.id === flight.id;

    let buttonLabel = 'Select Seat';
    if (flight.available_seats === 0) {
      buttonLabel = 'Full';
    } else if (mode === 'round-out') {
      buttonLabel = isSelectedOut ? '✓ Outbound Selected' : 'Select Outbound';
    } else if (mode === 'round-ret') {
      buttonLabel = isSelectedRet ? '✓ Return Selected' : 'Select Return & Seats';
    } else if (ownBooking) {
      buttonLabel = 'Book for Friend';
    }

    return (
      <div
        key={flight.id}
        className="flight-card"
        style={{
          borderColor: isSelectedOut || isSelectedRet ? '#2563eb' : undefined,
          background: isSelectedOut || isSelectedRet ? '#eff6ff' : undefined,
        }}
      >
        <div className="flight-main">
          <div style={{ display: 'flex', flexDirection: 'column', gap: '0.35rem', alignItems: 'flex-start' }}>
            <span className="flight-num-badge">{flight.flight_number}</span>
            {ownBooking && (
              <span style={{
                fontSize: '0.7rem',
                fontWeight: 700,
                padding: '0.15rem 0.5rem',
                borderRadius: 9999,
                background: '#dcfce7',
                color: '#15803d',
              }}>
                ✓ Your seat: {ownBooking.seat_number}
                {totalMyGroupBookings > 1 ? ` (+${totalMyGroupBookings - 1} friend)` : ''}
              </span>
            )}
          </div>

          <div className="route-display">
            <div className="route-stop">
              <div className="time">{formatTime(flight.departure_time)}</div>
              <div className="iata">{flight.origin}</div>
              <div className="city">{flight.origin_city}</div>
            </div>

            <div className="flight-line">
              <span className="flight-duration">Direct</span>
              <div className="line-art"></div>
            </div>

            <div className="route-stop">
              <div className="time">{formatTime(flight.arrival_time)}</div>
              <div className="iata">{flight.destination}</div>
              <div className="city">{flight.destination_city}</div>
            </div>
          </div>
        </div>

        <div className="flight-pricing">
          <div className="price">{priceLabel(flight)}</div>
          <span className={`seat-avail ${flight.available_seats > 5 ? 'plenty' : 'limited'}`}>
            {flight.available_seats > 0 ? `${flight.available_seats} seats left` : 'Sold Out'}
          </span>
          <button
            className="btn-primary"
            style={{ height: '38px', padding: '0 1.25rem', marginTop: '0.25rem' }}
            disabled={flight.available_seats === 0}
            onClick={() => {
              if (mode === 'round-out') handleSelectOutboundInRoundTrip(flight);
              else if (mode === 'round-ret') handleSelectReturnInRoundTrip(flight);
              else openBookingModal(flight, null);
            }}
          >
            {buttonLabel}
          </button>
        </div>
      </div>
    );
  };

  // Active leg data inside Seat Selection Modal
  const activeFlight = activeLeg === 'return' ? selectedReturn : selectedOutbound;
  const activeDetails = activeLeg === 'return' ? returnDetails : outboundDetails;
  const activeSeatKey = activeLeg === 'return' ? 'returnSeat' : 'outboundSeat';
  const activeOwnBooking = getUserOwnBookingOnFlight(activeFlight);

  const legFarePerPassenger =
    (selectedOutbound?.price_sek || 0) + (selectedReturn?.price_sek || 0);
  const totalFareSek = Math.round(legFarePerPassenger * passengers.length * 100) / 100;

  if (authLoading) {
    return (
      <div style={{ minHeight: '100vh', display: 'flex', flexDirection: 'column', alignItems: 'center', justifyContent: 'center', background: '#0f172a', color: 'white', gap: '1rem' }}>
        <div style={{ fontSize: '2.5rem' }}>✈️</div>
        <div style={{ fontSize: '1.2rem', fontWeight: 700 }}>SkyReserve</div>
        <div style={{ color: '#94a3b8', fontSize: '0.9rem' }}>Redirecting to Keycloak SSO...</div>
      </div>
    );
  }

  if (authError || !authenticated) {
    return (
      <div style={{ minHeight: '100vh', display: 'flex', flexDirection: 'column', alignItems: 'center', justifyContent: 'center', background: '#0f172a', color: 'white', gap: '1rem', padding: '2rem', textAlign: 'center' }}>
        <div style={{ fontSize: '2.5rem' }}>🔐</div>
        <div style={{ fontSize: '1.25rem', fontWeight: 700 }}>Authentication Required</div>
        <div style={{ color: '#94a3b8', maxWidth: 420, fontSize: '0.9rem' }}>
          {authError || 'Please sign in with your SkyReserve Keycloak account to continue.'}
        </div>
        <button className="btn-primary" onClick={() => window.location.reload()}>
          Retry Login
        </button>
      </div>
    );
  }

  return (
    <div>
      {/* Top Navigation */}
      <header className="navbar">
        <div className="brand">
          <span className="brand-logo">✈️</span>
          <div>
            <div className="brand-title">SkyReserve</div>
            <div className="brand-subtitle">Direct European Flight Portal</div>
          </div>
        </div>

        <div className="nav-actions">
          <button
            className="nav-btn"
            style={{
              background: activePage === 'flights' ? '#2563eb' : '#1e293b',
              border: '1px solid #334155',
            }}
            onClick={() => setActivePage('flights')}
          >
            <span>✈️ Flights</span>
          </button>

          <button
            className="nav-btn"
            style={{
              background: activePage === 'checkin' ? '#2563eb' : '#1e293b',
              border: '1px solid #334155',
            }}
            onClick={() => setActivePage('checkin')}
          >
            <span>🛂 Check-In</span>
          </button>

          <button className="nav-btn" onClick={() => setShowMyBookings(true)}>
            <span>📋 My Bookings ({myBookings.filter(b => b.status === 'CONFIRMED').length})</span>
          </button>

          <div className="user-badge">
            <span>👤</span>
            <span>{currentUser.name}</span>
            <span className="role-pill">{currentUser.role}</span>
          </div>

          {currentUser.role === 'admin' && (
            <button
              style={{ background: 'transparent', border: '1px solid #475569', color: '#94a3b8', padding: '0.4rem 0.75rem', borderRadius: 6, fontSize: '0.75rem', cursor: 'pointer' }}
              onClick={handleResetDemo}
              title="Reset flight schedules for live demo testing (Admin only)"
            >
              Reset Demo
            </button>
          )}

          <button
            style={{ background: 'transparent', border: '1px solid #475569', color: '#e2e8f0', padding: '0.4rem 0.85rem', borderRadius: 6, fontSize: '0.8rem', cursor: 'pointer' }}
            onClick={handleLogout}
          >
            Logout
          </button>
        </div>
      </header>

      {activePage === 'checkin' ? (
        <>
          <section className="hero-banner">
            <h1>Online Check-In</h1>
            <p>Check in using your Booking Reference or Flight Number and a passenger&apos;s last name</p>
          </section>

          <div className="search-box-container" style={{ maxWidth: '760px' }}>
            <form className="search-card" onSubmit={handleCheckinLookupSubmit}>
              <div className="search-grid" style={{ gridTemplateColumns: '1.2fr 1fr auto' }}>
                <div className="input-group">
                  <label>Booking Reference or Flight No.</label>
                  <input
                    type="text"
                    required
                    placeholder="e.g. BK-A1B2C3 or BA781"
                    value={checkinRef}
                    onChange={e => setCheckinRef(e.target.value.toUpperCase())}
                    style={{ textTransform: 'uppercase' }}
                  />
                </div>
                <div className="input-group">
                  <label>Passenger Last Name</label>
                  <input
                    type="text"
                    required
                    placeholder="e.g. Chai"
                    value={checkinLastName}
                    onChange={e => setCheckinLastName(e.target.value)}
                  />
                </div>
                <button type="submit" className="btn-primary" disabled={checkinLoading}>
                  {checkinLoading ? 'Searching...' : 'Find Booking'}
                </button>
              </div>
            </form>
          </div>

          <main className="main-container" style={{ maxWidth: '780px' }}>
            {!checkinResults ? (
              <div style={{ background: 'white', padding: '2.5rem', textAlign: 'center', borderRadius: 12, border: '1px solid #e2e8f0', color: '#64748b' }}>
                Enter your <strong>Booking Reference</strong> (e.g. <code>BK-XXXXXX</code>) or <strong>Flight Number</strong> (e.g. <code>BA781</code>) and <strong>a passenger&apos;s last name</strong> to retrieve your tickets and check in.
              </div>
            ) : (
              <div style={{ background: 'white', borderRadius: 12, border: '1px solid #e2e8f0', padding: '1.5rem' }}>
                <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: '1rem', borderBottom: '1px solid #e2e8f0', paddingBottom: '1rem', marginBottom: '1.25rem' }}>
                  <div>
                    <div style={{ fontSize: '0.8rem', color: '#64748b', fontWeight: 600 }}>BOOKING REFERENCE</div>
                    <div style={{ fontSize: '1.5rem', fontWeight: 800, color: '#1e3a8a' }}>{checkinResults[0]?.booking_ref}</div>
                    <div style={{ fontSize: '0.85rem', color: '#475569' }}>
                      {checkinResults.length} bundled ticket{checkinResults.length > 1 ? 's' : ''}
                    </div>
                  </div>
                  {checkinResults.some(b => !b.checked_in && b.status === 'CONFIRMED') && (() => {
                    const anyReady = checkinResults.some(b => b.can_checkin);
                    const hasScheduled = checkinResults.some(b => !b.checked_in && b.flight_status === 'SCHEDULED');
                    const bulkTitle = anyReady
                      ? 'Check in all eligible flights'
                      : hasScheduled
                        ? 'Check-in is only allowed 1hr before departure'
                        : 'Check-in is closed for past or ongoing flights';
                    return (
                      <span title={bulkTitle} style={{ display: 'inline-block', cursor: anyReady ? 'pointer' : 'not-allowed' }}>
                        <button
                          className="btn-primary"
                          disabled={!anyReady || checkinConfirming}
                          onClick={() => handleConfirmCheckin(null)}
                        >
                          {checkinConfirming ? 'Checking In...' : 'Check In Eligible Flights'}
                        </button>
                      </span>
                    );
                  })()}
                </div>

                {checkinResults.some(b => !b.checked_in && b.flight_status === 'SCHEDULED') && !checkinResults.some(b => b.can_checkin) && (
                  <div style={{
                    background: '#fffbeb',
                    border: '1px solid #fde68a',
                    color: '#92400e',
                    padding: '0.75rem 1rem',
                    borderRadius: 8,
                    fontSize: '0.88rem',
                    fontWeight: 600,
                    marginBottom: '1rem',
                  }}>
                    ⏳ You can&apos;t check in yet — check-in is only allowed 1 hour before departure.
                  </div>
                )}

                <div className="bookings-list">
                  {checkinResults.map(b => {
                    const badge = getFlightLifecycleBadge(b);
                    const disabledReason = b.flight_status === 'SCHEDULED'
                      ? 'Check-in is only allowed 1hr before departure'
                      : b.flight_status === 'ONGOING'
                        ? 'Flight is ongoing — check-in closed'
                        : b.flight_status === 'COMPLETED'
                          ? 'Flight has completed — check-in unavailable'
                          : 'Booking cancelled';
                    return (
                    <div
                      key={b.id}
                      className="booking-ticket"
                      style={{
                        borderLeftColor: badge.border,
                        opacity: b.status === 'CANCELLED' || b.flight_status === 'COMPLETED' ? 0.72 : 1,
                      }}
                    >
                      <div style={{ flex: 1 }}>
                        <div style={{ display: 'flex', alignItems: 'center', gap: '0.5rem', flexWrap: 'wrap' }}>
                          <span style={{ fontWeight: 800, fontSize: '1rem', color: '#0f172a' }}>
                            {b.flight_number} • {b.origin} → {b.destination}
                          </span>
                          {b.trip_type && (
                            <span style={{ fontSize: '0.7rem', fontWeight: 600, padding: '0.15rem 0.5rem', borderRadius: 9999, background: '#e0f2fe', color: '#0369a1' }}>
                              {b.trip_type === 'RETURN' ? 'Return Leg' : b.trip_type === 'OUTBOUND' ? 'Outbound Leg' : 'One-Way'}
                            </span>
                          )}
                          <span style={{
                            fontSize: '0.7rem',
                            fontWeight: 700,
                            padding: '0.15rem 0.55rem',
                            borderRadius: 9999,
                            background: badge.bg,
                            color: badge.color,
                          }}>
                            {badge.label}
                          </span>
                        </div>

                        <div className="booking-details-grid">
                          <div>
                            <span className="booking-detail-label">Date: </span>
                            <strong>{formatDate(b.departure_time)}</strong>
                          </div>
                          <div>
                            <span className="booking-detail-label">Flight Time: </span>
                            <strong>
                              {formatTime(b.departure_time)}
                              {b.arrival_time ? ` → ${formatTime(b.arrival_time)}` : ''}
                            </strong>
                          </div>
                          <div>
                            <span className="booking-detail-label">Passenger: </span>
                            <strong>{b.passenger_name}</strong>
                          </div>
                          <div>
                            <span className="booking-detail-label">Passport No: </span>
                            <strong>{b.passport_number || '—'}</strong>
                          </div>
                          <div>
                            <span className="booking-detail-label">Seat: </span>
                            <strong>{b.seat_number}</strong>
                          </div>
                          {b.checked_in && b.checked_in_at && (
                            <div>
                              <span className="booking-detail-label">Checked In At: </span>
                              <strong>{formatTime(b.checked_in_at)}</strong>
                            </div>
                          )}
                          {!b.checked_in && b.flight_status === 'SCHEDULED' && b.checkin_opens_at && (
                            <div style={{ gridColumn: '1 / -1', color: '#64748b', fontSize: '0.8rem' }}>
                              Check-in opens 1h before departure: <strong>{formatDate(b.checkin_opens_at)} at {formatTime(b.checkin_opens_at)}</strong>
                            </div>
                          )}
                        </div>
                      </div>

                      {!b.checked_in && (
                        <span
                          title={b.can_checkin ? 'Check in now' : disabledReason}
                          style={{ display: 'inline-block', cursor: b.can_checkin ? 'pointer' : 'not-allowed' }}
                        >
                          <button
                            className="btn-primary"
                            style={{ height: '38px', padding: '0 1rem', whiteSpace: 'nowrap' }}
                            disabled={!b.can_checkin || checkinConfirming}
                            onClick={() => handleConfirmCheckin([b.id])}
                          >
                            Check In
                          </button>
                        </span>
                      )}
                    </div>
                  );
                  })}
                </div>
              </div>
            )}
          </main>
        </>
      ) : (
        <>
          {/* Hero Banner */}
          <section className="hero-banner">
            <h1>Direct European Flight Booking</h1>
            <p>Book one-way or return trips — solo or together with friends</p>
          </section>

          {/* Search Filter Card */}
          <datalist id="airport-list">
            {AIRPORTS.map(a => <option key={a.code} value={a.code}>{a.label}</option>)}
          </datalist>

          <div className="search-box-container">
            <div className="search-card">
              <div className="trip-type-tabs">
                <button
                  type="button"
                  className={`trip-tab ${tripType === 'one-way' ? 'active' : ''}`}
                  onClick={() => {
                    setTripType('one-way');
                    setSelectedOutbound(null);
                    setSelectedReturn(null);
                  }}
                >
                  One-Way
                </button>
                <button
                  type="button"
                  className={`trip-tab ${tripType === 'round-trip' ? 'active' : ''}`}
                  onClick={() => {
                    setTripType('round-trip');
                    setSelectedOutbound(null);
                    setSelectedReturn(null);
                  }}
                >
                  Round-Trip (Return)
                </button>
              </div>

              <div className="search-grid">
                <div className="input-group">
                  <label>Origin <span style={{ fontSize: '0.75rem', color: '#94a3b8' }}>(IATA)</span></label>
                  <input
                    type="text"
                    list="airport-list"
                    placeholder="e.g. ARN"
                    maxLength={3}
                    value={searchOrigin}
                    onChange={e => setSearchOrigin(e.target.value.toUpperCase())}
                    style={{ textTransform: 'uppercase' }}
                  />
                </div>

                <div className="input-group">
                  <label>Destination <span style={{ fontSize: '0.75rem', color: '#94a3b8' }}>(IATA)</span></label>
                  <input
                    type="text"
                    list="airport-list"
                    placeholder="e.g. LHR"
                    maxLength={3}
                    value={searchDest}
                    onChange={e => setSearchDest(e.target.value.toUpperCase())}
                    style={{ textTransform: 'uppercase' }}
                  />
                </div>

                <div className="input-group">
                  <label>Departure Date</label>
                  <input
                    type="date"
                    value={searchDate}
                    onChange={e => handleDepartureDateChange(e.target.value)}
                  />
                </div>

                {tripType === 'round-trip' && (
                  <div className="input-group">
                    <label>Return Date</label>
                    <input
                      type="date"
                      min={searchDate}
                      value={returnDate}
                      onChange={e => setReturnDate(e.target.value)}
                    />
                  </div>
                )}

                <button className="btn-primary" onClick={loadFlights}>
                  Search Flights
                </button>
              </div>
            </div>
          </div>

            {/* Main Content Area */}
          <main className="main-container">
            {loading ? (
              <div style={{ textAlign: 'center', padding: '3rem', color: '#64748b' }}>Loading schedules...</div>
            ) : tripType === 'one-way' ? (
              <>
                <div className="results-header">
                  <h2>Available Direct Flights ({flights.length})</h2>
                  {flights.length > 0 && (
                    <span style={{ fontSize: '0.85rem', color: '#64748b' }}>Sorted by departure time</span>
                  )}
                </div>

                {flights.length === 0 ? (
                  <div style={{ background: 'white', padding: '3rem', textAlign: 'center', borderRadius: 12, border: '1px solid #e2e8f0' }}>
                    <p style={{ fontSize: '1.1rem', fontWeight: 600, color: '#334155' }}>No flights found matching your route and date.</p>
                    <p style={{ fontSize: '0.9rem', color: '#64748b', marginTop: '0.5rem' }}>Enter origin and destination IATA codes (e.g. ARN → LHR) and click Search Flights.</p>
                  </div>
                ) : (
                  flights.map((flight) => renderFlightCard(flight, 'one-way'))
                )}
              </>
            ) : (
              <>
                <div className="results-header">
                  <h2>Combined Round-Trip Deals ({roundTripOffers.length})</h2>
                  {roundTripOffers.length > 0 && (
                    <span style={{ fontSize: '0.85rem', color: '#64748b' }}>Sorted by cheapest total fare</span>
                  )}
                </div>

                {roundTripOffers.length === 0 ? (
                  <div style={{ background: 'white', padding: '3rem', textAlign: 'center', borderRadius: 12, border: '1px solid #e2e8f0' }}>
                    <p style={{ fontSize: '1.1rem', fontWeight: 600, color: '#334155' }}>No combined round-trip deals found.</p>
                    <p style={{ fontSize: '0.9rem', color: '#64748b', marginTop: '0.5rem' }}>
                      Enter Origin &amp; Destination IATA codes (e.g. ARN → LHR) and dates, then click Search Flights.
                    </p>
                  </div>
                ) : (
                  roundTripOffers.map((bundle, idx) => {
                    const out = bundle.outbound;
                    const ret = bundle.return_flight;
                    const ownOut = getUserOwnBookingOnFlight(out);
                    const ownRet = getUserOwnBookingOnFlight(ret);
                    return (
                      <div key={bundle.id} className="flight-card" style={{ alignItems: 'stretch' }}>
                        <div style={{ flex: 1, display: 'flex', flexDirection: 'column', gap: '1rem' }}>
                          {idx === 0 && (
                            <div>
                              <span style={{
                                fontSize: '0.72rem',
                                fontWeight: 700,
                                padding: '0.2rem 0.6rem',
                                borderRadius: 9999,
                                background: '#dcfce7',
                                color: '#15803d',
                              }}>
                                Cheapest Round-Trip
                              </span>
                            </div>
                          )}

                          {/* Outbound leg row */}
                          <div className="flight-main" style={{ gap: '1.5rem' }}>
                            <div style={{ minWidth: '105px' }}>
                              <div style={{ fontSize: '0.7rem', fontWeight: 700, color: '#64748b', textTransform: 'uppercase' }}>
                                Outbound • {formatDate(out.departure_time)}
                              </div>
                              <span className="flight-num-badge" style={{ display: 'inline-block', marginTop: '0.2rem' }}>{out.flight_number}</span>
                              {ownOut && (
                                <div style={{ fontSize: '0.7rem', fontWeight: 700, color: '#15803d', marginTop: '0.2rem' }}>
                                  ✓ Seat {ownOut.seat_number}
                                </div>
                              )}
                            </div>

                            <div className="route-display">
                              <div className="route-stop">
                                <div className="time">{formatTime(out.departure_time)}</div>
                                <div className="iata">{out.origin}</div>
                                <div className="city">{out.origin_city}</div>
                              </div>
                              <div className="flight-line">
                                <span className="flight-duration">Direct</span>
                                <div className="line-art"></div>
                              </div>
                              <div className="route-stop">
                                <div className="time">{formatTime(out.arrival_time)}</div>
                                <div className="iata">{out.destination}</div>
                                <div className="city">{out.destination_city}</div>
                              </div>
                            </div>
                          </div>

                          <div style={{ borderTop: '1px dashed #e2e8f0' }} />

                          {/* Return leg row */}
                          <div className="flight-main" style={{ gap: '1.5rem' }}>
                            <div style={{ minWidth: '105px' }}>
                              <div style={{ fontSize: '0.7rem', fontWeight: 700, color: '#64748b', textTransform: 'uppercase' }}>
                                Return • {formatDate(ret.departure_time)}
                              </div>
                              <span className="flight-num-badge" style={{ display: 'inline-block', marginTop: '0.2rem' }}>{ret.flight_number}</span>
                              {ownRet && (
                                <div style={{ fontSize: '0.7rem', fontWeight: 700, color: '#15803d', marginTop: '0.2rem' }}>
                                  ✓ Seat {ownRet.seat_number}
                                </div>
                              )}
                            </div>

                            <div className="route-display">
                              <div className="route-stop">
                                <div className="time">{formatTime(ret.departure_time)}</div>
                                <div className="iata">{ret.origin}</div>
                                <div className="city">{ret.origin_city}</div>
                              </div>
                              <div className="flight-line">
                                <span className="flight-duration">Direct</span>
                                <div className="line-art"></div>
                              </div>
                              <div className="route-stop">
                                <div className="time">{formatTime(ret.arrival_time)}</div>
                                <div className="iata">{ret.destination}</div>
                                <div className="city">{ret.destination_city}</div>
                              </div>
                            </div>
                          </div>
                        </div>

                        <div className="flight-pricing" style={{ justifyContent: 'center', borderLeft: '1px solid #e2e8f0', paddingLeft: '1.5rem', marginLeft: '1.5rem' }}>
                          <div style={{ fontSize: '0.75rem', color: '#64748b' }}>Total Return Fare</div>
                          <div className="price">{bundle.total_price_sek} SEK</div>
                          <span className={`seat-avail ${bundle.available_seats > 5 ? 'plenty' : 'limited'}`}>
                            {bundle.available_seats > 0 ? `${bundle.available_seats} seats left` : 'Sold Out'}
                          </span>
                          <button
                            className="btn-primary"
                            style={{ height: '40px', padding: '0 1.25rem', marginTop: '0.25rem', whiteSpace: 'nowrap' }}
                            disabled={bundle.available_seats === 0}
                            onClick={() => openBookingModal(out, ret)}
                          >
                            {bundle.available_seats === 0
                              ? 'Full'
                              : (ownOut || ownRet) ? 'Book for Friend' : 'Select Seats'}
                          </button>
                        </div>
                      </div>
                    );
                  })
                )}
              </>
            )}
          </main>
        </>
      )}

      {/* Seat Selection & Passenger Modal */}
      {modalOpen && selectedOutbound && (
        <div className="modal-backdrop">
          <div className="modal-content">
            <div className="modal-header">
              <div>
                <h3 style={{ fontSize: '1.25rem', fontWeight: 700 }}>
                  {selectedReturn ? 'Round-Trip Seat Selection' : `Select Seat • ${selectedOutbound.flight_number}`}
                </h3>
                <p style={{ fontSize: '0.85rem', color: '#64748b' }}>
                  {activeFlight?.flight_number}: {activeFlight?.origin} → {activeFlight?.destination} • {formatDate(activeFlight?.departure_time)} at {formatTime(activeFlight?.departure_time)}
                </p>
              </div>
              <button className="close-btn" onClick={handleCloseModal}>✕</button>
            </div>

            {/* Outbound / Return tabs for round-trip */}
            {selectedReturn && (
              <div style={{ display: 'flex', gap: '0.5rem', marginBottom: '1rem' }}>
                <button
                  type="button"
                  className={activeLeg === 'outbound' ? 'btn-primary' : 'btn-secondary'}
                  style={{ flex: 1, height: 'auto', padding: '0.6rem' }}
                  onClick={() => setActiveLeg('outbound')}
                >
                  Outbound ({selectedOutbound.origin} → {selectedOutbound.destination})
                </button>
                <button
                  type="button"
                  className={activeLeg === 'return' ? 'btn-primary' : 'btn-secondary'}
                  style={{ flex: 1, height: 'auto', padding: '0.6rem' }}
                  onClick={() => setActiveLeg('return')}
                >
                  Return ({selectedReturn.origin} → {selectedReturn.destination})
                </button>
              </div>
            )}

            {activeOwnBooking && (
              <div style={{
                background: '#eff6ff',
                border: '1px solid #bfdbfe',
                color: '#1e3a8a',
                padding: '0.75rem 1rem',
                borderRadius: 8,
                fontSize: '0.85rem',
                marginBottom: '1rem',
              }}>
                You already hold seat <strong>{activeOwnBooking.seat_number}</strong> on flight <strong>{activeFlight?.flight_number}</strong>. Enter a friend&apos;s name &amp; email below to book a seat for them.
              </div>
            )}

            {/* Selecting seat indicator per passenger */}
            <div style={{ display: 'flex', flexWrap: 'wrap', gap: '0.5rem', marginBottom: '0.75rem', alignItems: 'center' }}>
              <span style={{ fontSize: '0.8rem', fontWeight: 600, color: '#64748b' }}>Assign seat for:</span>
              {passengers.map((p, idx) => (
                <button
                  key={`pill-${idx}`}
                  type="button"
                  onClick={() => setActivePassengerIdx(idx)}
                  style={{
                    border: activePassengerIdx === idx ? '2px solid #2563eb' : '1px solid #cbd5e1',
                    background: activePassengerIdx === idx ? '#eff6ff' : 'white',
                    color: '#0f172a',
                    padding: '0.3rem 0.65rem',
                    borderRadius: 9999,
                    fontSize: '0.8rem',
                    fontWeight: 600,
                    cursor: 'pointer',
                  }}
                >
                  P{idx + 1}: {p.name.trim() || 'Passenger'} ({p[activeSeatKey] || 'No seat'})
                </button>
              ))}
            </div>

            <div className="seat-map-wrapper">
              <div className="plane-nose">Cockpit</div>
              <div className="seat-grid">
                {[1, 2, 3, 4, 5, 6, 7, 8, 9, 10].map(row => (
                  <div key={`row-${row}`} className="seat-row">
                    <span className="row-num">{row}</span>
                    {['A', 'B'].map(col => {
                      const seatId = `${row}${col}`;
                      const isBooked = activeDetails?.booked_seats.includes(seatId);
                      const ownerIdx = passengers.findIndex((p) => p[activeSeatKey] === seatId);
                      const isSelectedActive = ownerIdx === activePassengerIdx;
                      const isSelectedFriend = ownerIdx !== -1 && ownerIdx !== activePassengerIdx;
                      return (
                        <button
                          key={seatId}
                          type="button"
                          className={`seat-btn ${isSelectedActive ? 'selected' : isSelectedFriend ? 'selected-friend' : ''}`}
                          disabled={isBooked || isSelectedFriend}
                          title={isBooked ? 'Occupied' : isSelectedFriend ? `Selected for Passenger ${ownerIdx + 1}` : `Seat ${seatId}`}
                          onClick={() => handleSeatClick(seatId)}
                        >
                          {seatId}
                        </button>
                      );
                    })}
                    <div className="aisle"></div>
                    {['C', 'D'].map(col => {
                      const seatId = `${row}${col}`;
                      const isBooked = activeDetails?.booked_seats.includes(seatId);
                      const ownerIdx = passengers.findIndex((p) => p[activeSeatKey] === seatId);
                      const isSelectedActive = ownerIdx === activePassengerIdx;
                      const isSelectedFriend = ownerIdx !== -1 && ownerIdx !== activePassengerIdx;
                      return (
                        <button
                          key={seatId}
                          type="button"
                          className={`seat-btn ${isSelectedActive ? 'selected' : isSelectedFriend ? 'selected-friend' : ''}`}
                          disabled={isBooked || isSelectedFriend}
                          title={isBooked ? 'Occupied' : isSelectedFriend ? `Selected for Passenger ${ownerIdx + 1}` : `Seat ${seatId}`}
                          onClick={() => handleSeatClick(seatId)}
                        >
                          {seatId}
                        </button>
                      );
                    })}
                  </div>
                ))}
              </div>

              <div className="seat-legend">
                <div className="legend-item"><div className="legend-box available"></div> Available</div>
                <div className="legend-item"><div className="legend-box selected"></div> Active Passenger</div>
                {passengers.length > 1 && (
                  <div className="legend-item"><div className="legend-box" style={{ background: '#0f766e', borderColor: '#115e59' }}></div> Other Passenger</div>
                )}
                <div className="legend-item"><div className="legend-box booked"></div> Occupied</div>
              </div>
            </div>

            <form onSubmit={handleConfirmBooking}>
              {passengers.map((p, idx) => (
                <div
                  key={`pax-${idx}`}
                  className={`passenger-card ${activePassengerIdx === idx ? 'active' : ''}`}
                  onClick={() => setActivePassengerIdx(idx)}
                >
                  <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '0.6rem' }}>
                    <div style={{ fontWeight: 700, fontSize: '0.9rem', color: '#1e3a8a' }}>
                      Passenger {idx + 1} {idx === 0 && !activeOwnBooking ? '(You)' : '(Friend)'}
                    </div>
                    <div style={{ display: 'flex', alignItems: 'center', gap: '0.5rem', fontSize: '0.8rem' }}>
                      <span>
                        {selectedReturn ? 'Out: ' : 'Seat: '}
                        <strong>{p.outboundSeat || '—'}</strong>
                      </span>
                      {selectedReturn && (
                        <span>
                          • Ret: <strong>{p.returnSeat || '—'}</strong>
                        </span>
                      )}
                      {passengers.length > 1 && (
                        <button
                          type="button"
                          className="btn-cancel"
                          style={{ padding: '0.2rem 0.55rem', fontSize: '0.75rem' }}
                          onClick={(ev) => {
                            ev.stopPropagation();
                            handleRemovePassenger(idx);
                          }}
                        >
                          Remove
                        </button>
                      )}
                    </div>
                  </div>

                  <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(150px, 1fr))', gap: '0.75rem' }}>
                    <div className="input-group">
                      <label>Full Name</label>
                      <input
                        type="text"
                        required
                        placeholder={idx === 0 && !activeOwnBooking ? 'Your full name' : "Friend's full name"}
                        value={p.name}
                        onChange={e => handlePassengerField(idx, 'name', e.target.value)}
                      />
                    </div>
                    <div className="input-group">
                      <label>Email Address</label>
                      <input
                        type="email"
                        required
                        placeholder={idx === 0 && !activeOwnBooking ? 'you@example.com' : 'friend@example.com'}
                        value={p.email}
                        onChange={e => handlePassengerField(idx, 'email', e.target.value)}
                      />
                    </div>
                    <div className="input-group">
                      <label>Passport Number</label>
                      <input
                        type="text"
                        required
                        minLength={4}
                        placeholder="e.g. A12345678"
                        value={p.passport}
                        onChange={e => handlePassengerField(idx, 'passport', e.target.value.toUpperCase())}
                        style={{ textTransform: 'uppercase' }}
                      />
                    </div>
                  </div>
                </div>
              ))}

              <div style={{ marginBottom: '1rem' }}>
                <button
                  type="button"
                  className="btn-secondary"
                  style={{ width: '100%' }}
                  onClick={handleAddPassenger}
                >
                  + Add Another Passenger (Book for a Friend)
                </button>
              </div>

              <div style={{ background: '#f1f5f9', padding: '1rem', borderRadius: 8, display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '1rem' }}>
                <div>
                  <div style={{ fontSize: '0.8rem', color: '#64748b' }}>
                    Passengers: {passengers.length} {selectedReturn ? '• Round-Trip' : '• One-Way'}
                  </div>
                  <div style={{ fontSize: '0.95rem', fontWeight: 700, color: '#1e3a8a' }}>
                    {passengers.map((p, i) => `P${i + 1}: ${p.outboundSeat || '?'}${selectedReturn ? `/${p.returnSeat || '?'}` : ''}`).join(' • ')}
                  </div>
                </div>
                <div style={{ textAlign: 'right' }}>
                  <div style={{ fontSize: '0.8rem', color: '#64748b' }}>Total Fare</div>
                  <div style={{ fontSize: '1.2rem', fontWeight: 800 }}>{totalFareSek} SEK</div>
                </div>
              </div>

              {modalError && (
                <div style={{
                  background: '#fef2f2',
                  border: '1px solid #fecaca',
                  color: '#b91c1c',
                  padding: '0.75rem 1rem',
                  borderRadius: 8,
                  fontSize: '0.88rem',
                  fontWeight: 600,
                  marginBottom: '1rem',
                }}>
                  ⚠️ {modalError}
                </div>
              )}

              <button
                type="submit"
                className="btn-primary"
                style={{ width: '100%', height: '48px', fontSize: '1rem' }}
                disabled={submitting}
              >
                {submitting ? 'Confirming Reservation...' : `Confirm ${passengers.length > 1 || selectedReturn ? 'Reservations' : 'Reservation'}`}
              </button>
            </form>
          </div>
        </div>
      )}

      {/* My Bookings Modal */}
      {showMyBookings && (
        <div className="modal-backdrop">
          <div className="modal-content" style={{ maxWidth: '660px' }}>
            <div className="modal-header">
              <h3 style={{ fontSize: '1.25rem', fontWeight: 700 }}>My Bookings</h3>
              <button className="close-btn" onClick={() => setShowMyBookings(false)}>✕</button>
            </div>

            <div className="bookings-list">
              {myBookings.length === 0 ? (
                <p style={{ textAlign: 'center', color: '#64748b', padding: '2rem' }}>No bookings found yet.</p>
              ) : (
                Object.entries(
                  myBookings.reduce((groups, b) => {
                    const key = b.booking_ref || `SINGLE-${b.id}`;
                    if (!groups[key]) groups[key] = [];
                    groups[key].push(b);
                    return groups;
                  }, {})
                ).map(([ref, items]) => {
                  const hasActiveUpcoming = items.some(b => b.status === 'CONFIRMED' && b.flight_status !== 'COMPLETED');
                  const sample = items[0];
                  return (
                    <div
                      key={ref}
                      style={{
                        border: '1px solid #cbd5e1',
                        borderRadius: 10,
                        padding: '1rem',
                        background: '#f8fafc',
                      }}
                    >
                      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: '0.5rem', marginBottom: '0.75rem' }}>
                        <div>
                          <span style={{ fontSize: '0.8rem', color: '#64748b', fontWeight: 600 }}>Booking Reference: </span>
                          <span style={{ fontWeight: 800, fontSize: '1.1rem', color: '#1e3a8a' }}>{ref}</span>
                          <span style={{ fontSize: '0.78rem', color: '#64748b', marginLeft: '0.5rem' }}>
                            ({items.length} ticket{items.length > 1 ? 's' : ''})
                          </span>
                        </div>
                        {hasActiveUpcoming && (
                          <button
                            className="btn-secondary"
                            style={{ padding: '0.35rem 0.75rem', fontSize: '0.8rem' }}
                            onClick={() => handleGoToCheckinFromBundle(ref, sample?.passenger_name)}
                          >
                            Check-In →
                          </button>
                        )}
                      </div>

                      <div style={{ display: 'flex', flexDirection: 'column', gap: '0.6rem' }}>
                        {items.map(b => {
                          const badge = getFlightLifecycleBadge(b);
                          return (
                          <div
                            key={b.id}
                            className="booking-ticket"
                            style={{
                              opacity: b.status === 'CANCELLED' || b.flight_status === 'COMPLETED' ? 0.7 : 1,
                              borderLeftColor: badge.border,
                              padding: '0.9rem 1rem',
                            }}
                          >
                            <div style={{ flex: 1 }}>
                              <div style={{ display: 'flex', alignItems: 'center', gap: '0.45rem', flexWrap: 'wrap' }}>
                                <span style={{
                                  fontSize: '0.7rem',
                                  fontWeight: 700,
                                  padding: '0.15rem 0.5rem',
                                  borderRadius: 9999,
                                  background: badge.bg,
                                  color: badge.color,
                                }}>
                                  {badge.label}
                                </span>
                                {b.trip_type && (
                                  <span style={{
                                    fontSize: '0.7rem',
                                    fontWeight: 600,
                                    padding: '0.15rem 0.5rem',
                                    borderRadius: 9999,
                                    background: '#e0f2fe',
                                    color: '#0369a1',
                                  }}>
                                    {b.trip_type === 'RETURN' ? 'Return Leg' : b.trip_type === 'OUTBOUND' ? 'Outbound Leg' : 'One-Way'}
                                  </span>
                                )}
                              </div>

                              <div className="booking-details-grid">
                                <div>
                                  <span className="booking-detail-label">Flight No: </span>
                                  <strong>{b.flight_number}</strong>
                                </div>
                                <div>
                                  <span className="booking-detail-label">Route: </span>
                                  <strong>{b.origin} → {b.destination}</strong>
                                </div>
                                <div>
                                  <span className="booking-detail-label">Date: </span>
                                  <strong>{formatDate(b.departure_time)}</strong>
                                </div>
                                <div>
                                  <span className="booking-detail-label">Flight Time: </span>
                                  <strong>
                                    {formatTime(b.departure_time)}
                                    {b.arrival_time ? ` → ${formatTime(b.arrival_time)}` : ''}
                                  </strong>
                                </div>
                                <div>
                                  <span className="booking-detail-label">Seat: </span>
                                  <strong>{b.seat_number}</strong>
                                </div>
                                <div>
                                  <span className="booking-detail-label">Passenger: </span>
                                  <strong>{b.passenger_name}</strong>
                                </div>
                                <div>
                                  <span className="booking-detail-label">Passport No: </span>
                                  <strong>{b.passport_number || '—'}</strong>
                                </div>
                              </div>

                              {b.duffel_order_id && (
                                <div style={{ fontSize: '0.72rem', color: '#94a3b8', marginTop: '0.4rem' }}>
                                  Airline Order ID: {b.duffel_order_id}
                                </div>
                              )}
                            </div>

                            {b.can_cancel ? (
                              <button className="btn-cancel" onClick={() => handleCancelBooking(b.id)}>
                                Cancel
                              </button>
                            ) : b.status === 'CONFIRMED' && (
                              <span style={{ fontSize: '0.75rem', color: '#64748b', fontWeight: 600, whiteSpace: 'nowrap' }}>
                                {b.flight_status === 'ONGOING' ? 'In Flight' : 'Completed'}
                              </span>
                            )}
                          </div>
                        );
                        })}
                      </div>
                    </div>
                  );
                })
              )}
            </div>
          </div>
        </div>
      )}

      {/* Toast Notification */}
      {toast && (
        <div className="toast-container">
          <div className={`toast ${toast.type}`}>
            {toast.message}
          </div>
        </div>
      )}
    </div>
  );
}
