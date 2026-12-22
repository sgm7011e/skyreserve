# GDPR Compliance & Data Privacy Considerations (REQ24)

This document describes the personal data processed by **SkyReserve**, the purposes and legal bases for processing, technical privacy controls, retention decisions, and remaining limitations for **REQ24**.

---

## 1. Personal Data Inventory & Purposes

SkyReserve collects only the personal data required to authenticate users, reserve flight seats, issue airline orders, and verify passengers at check-in.

| Component / Store | Data Fields | Purpose | Legal Basis (GDPR Art. 6) | Source |
| --- | --- | --- | --- | --- |
| **Keycloak (`keycloakdb`)** | `username`, `firstName`, `lastName`, `email`, hashed password, role (`passenger`/`admin`) | User authentication (OIDC/PKCE S256) and role-based access control | Art. 6(1)(b) Contract performance; Art. 6(1)(f) Security | [`keycloak/realm-export.json`](../keycloak/realm-export.json) |
| **App Database (`appdb`, `bookings`)** | `user_id` (Keycloak `sub` UUID), `passenger_name`, `passenger_email`, `passport_number`, `seat_number`, `booking_ref` | Seat reservation, ticket management, bundled PNR check-in, and owner scoping | Art. 6(1)(b) Contract performance | [`backend/app/models.py`](../backend/app/models.py) |
| **Duffel API v2 (External Processor, live mode)** | `given_name`, `family_name`, `email`, `passport_number` (`identity_documents`) | Airline offer ordering and cancellation (Saga compensation) over HTTPS | Art. 6(1)(b) Contract performance | [`backend/app/duffel.py`](../backend/app/duffel.py) |

---

## 2. Data Privacy & Security Measures

- **Authentication & Token Verification:** All booking, check-in, and profile endpoints require a valid RS256 Bearer JWT issued by Keycloak and verified via JWKS in [`backend/app/auth.py`](../backend/app/auth.py).
- **Object-Level Authorization & Anti-Enumeration:**
  - `GET /api/bookings/my` returns only records where `Booking.user_id == current_user.user_id`.
  - `DELETE /api/bookings/{id}` and `POST /api/checkin/*` enforce owner-or-admin checks (`REQ20` in [`backend/app/main.py`](../backend/app/main.py)). Unauthorized check-in lookups return `404 Not Found` rather than `403` so booking references cannot be enumerated.
- **Data Minimization:**
  - Public flight endpoints (`GET /api/flights`, `GET /api/flights/{id}`) return only schedules and anonymous occupied seat IDs (e.g., `["1A", "1B"]`) — never passenger names, emails, or passport numbers.
  - Sensitive fields not needed for the prototype (such as home address, real date of birth, or personal phone number) are not collected or stored; sandbox airline calls use fixed non-personal placeholder defaults (`born_on="1990-01-01"`, `phone_number="+46700000000"`) in [`backend/app/duffel.py`](../backend/app/duffel.py).
- **Transport & Secret Management:**
  - Public browser and API traffic is encrypted via HTTPS/TLS using Traefik and `cert-manager` (`letsencrypt-prod`) in [`helm/skyreserve/templates/ingress.yaml`](../helm/skyreserve/templates/ingress.yaml) and [`helm/skyreserve/templates/keycloak.yaml`](../helm/skyreserve/templates/keycloak.yaml).
  - Database passwords, admin credentials, and `DUFFEL_API_KEY` are stored in Kubernetes `Secret`s ([`helm/skyreserve/templates/secrets.yaml`](../helm/skyreserve/templates/secrets.yaml)) and local `.env` excluded by [`.gitignore`](../.gitignore).

---

## 3. Data Access, Retention & Deletion Decisions

- **Right of Access (GDPR Art. 15):** Authenticated users can inspect all bookings and stored passenger details associated with their account via `GET /api/bookings/my` (**My Bookings**).
- **Cancellation vs. Erasure (GDPR Art. 17):** Calling `DELETE /api/bookings/{id}` cancels the airline order (in live mode), releases the seat, and sets `status = "CANCELLED"` rather than hard-deleting the row so booking history and audit trails remain consistent.
- **Known Limitations & Planned Improvements:**
  - **No automated retention purge or self-service erasure endpoint:** Completed or cancelled bookings remain in PostgreSQL until an administrator resets demo data (`POST /api/admin/reset`) or manually deletes rows. A production deployment should add a scheduled retention job (e.g., anonymizing `passenger_name`, `passenger_email`, and `passport_number` 30 days after `arrival_time`) and a self-service account/data deletion workflow.
  - **Passport storage:** `passport_number` is currently stored as plaintext `VARCHAR(30)` in PostgreSQL; in production, it should be encrypted at rest or tokenized after airline order creation.

---

## 4. Appendix A Checklist Entry (REQ24)

> **REQ24 [x]:** Personal data (`user_id`, `passenger_name`, `passenger_email`, `passport_number`, and Keycloak account credentials) and their contractual/security purposes are documented in `Report/gdpr-compliance.md`. Access is restricted via Keycloak RS256 JWT verification (`backend/app/auth.py`) and owner/admin checks (`backend/app/main.py`), while public flight/seat endpoints expose only anonymous seat codes (`booked_seats`) without PII. Retention uses soft cancellation (`status="CANCELLED"`), and automated post-flight anonymization/encryption at rest for passport numbers are documented as remaining production gaps.
