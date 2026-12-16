# SkyReserve
> Group 8 - Darren Chai, Tay Chew Yun, Xena Lim

## Project Overview

**SkyReserve** is a direct European flight booking platform offering non-stop routes between major European hubs and Scandinavian destinations, including:
- **ARN** — Stockholm Arlanda
- **LHR** — London Heathrow
- **CDG** — Paris Charles de Gaulle
- **BER** — Berlin Brandenburg
- **AMS** — Amsterdam Schiphol
- **BCN** — Barcelona El Prat
- **FCO** — Rome Fiumicino
- **LLA** — Luleå Kallax

## Architecture Diagram

```mermaid
---
config:
  flowchart:
    nodeSpacing: 70
    rankSpacing: 100
---
flowchart LR
    Client([Client Browser]) -->|HTTPS| Ingress[Traefik Ingress + Let's Encrypt TLS]

    subgraph K3s["K3s Cluster — namespace: skyreserve (group-8-m7011e-ltu.se)"]
        direction LR
        Ingress -->|/| Frontend[Frontend<br/>Port 80]
        Ingress -->|/api, /health| Backend[Backend API<br/>Python 3.11 FastAPI :8000<br/>Flights · Bookings · Check-In]
        Ingress -->|keycloak subdomain| Keycloak[Keycloak 23.0<br/>OIDC / JWT]

        Backend -->|JWKS RS256 Check| Keycloak
        Backend -->|SQL :5432| AppDB[(appdb<br/>PostgreSQL 16)]
        Keycloak -->|SQL :5432| KCDB[(keycloakdb<br/>PostgreSQL 16)]
    end

    Backend -->|HTTPS REST v2| Duffel[Duffel Flight API<br/>External]

    subgraph GitOps["CI/CD & GitOps (Active)"]
        direction LR
        GH[GitHub Actions] -->|Push SHA Images| GHCR[GHCR Registry]
        GH -->|Update values.yaml| Helm[Helm Chart]
        Argo[Argo CD] -->|Auto-Sync| Backend
        GHCR -.->|Pull Images| Backend
    end

## Database Design (REQ8 & REQ9)

### Database Choice
PostgreSQL was selected because flights and bookings contain
structured, related data. It supports ACID transactions, row
locking and unique indexes to prevent double booking.

### Database Schema

```mermaid
erDiagram
    FLIGHTS ||--o{ BOOKINGS : has
    FLIGHTS {
        int id PK
        string flight_number
        string origin
        string destination
        datetime departure_time
        int available_seats
    }
    BOOKINGS {
        int id PK
        int flight_id FK
        string user_id
        string booking_ref
        string seat_number
        string status
        boolean checked_in
    }
```

One local flight can have multiple bookings. Each booking
references a local flight, while external Duffel bookings may
have a null flight_id. The user_id identifies the Keycloak user.

A partial unique index prevents duplicate confirmed seat
reservations for the same flight.

## Load Testing and Performance Analysis (REQ17 & REQ18)

The script `scripts/load_test.py` simulates concurrent flight
search requests against the local Docker system in mock mode.
Each concurrency level executes 100 requests.

| Users | Avg latency (ms) | P95 (ms) | Requests/s | Failures |
|---|---|---|---|---|
| 1 | 8.32 | 11.72 | 118.95 | 0 |
| 5 | 35.26 | 48.87 | 138.90 | 0 |
| 10 | 67.10 | 95.92 | 140.32 | 0 |
| 20 | 122.20 | 171.99 | 148.01 | 0 |

All 400 requests succeeded. Throughput increased by 24.4%
between 1 and 20 concurrent users, while latency increased.

Throughput begins to plateau after 5 concurrent users,
suggesting processing or database resource contention.
CPU and database monitoring would be needed to confirm
the exact bottleneck.

Potential improvements include horizontal backend scaling,
database query optimisation and caching.

## Security and Privacy

### SQL Injection and XSS Protection (REQ21)
SQLAlchemy uses parameterised queries to reduce SQL injection
risks. React escapes rendered text by default to reduce XSS
risks. FastAPI also validates incoming request data.

### Certificate Management (REQ23)
Traefik handles external HTTPS connections. cert-manager
is configured to obtain and automatically renew TLS certificates
through the Let's Encrypt ClusterIssuer. Certificates are
stored in Kubernetes Secrets and used by Ingress.

### GDPR Considerations (REQ24)
SkyReserve processes passenger names, emails, passport numbers
and booking information for reservation purposes. The system
should follow GDPR principles of data minimisation, transparency
and storage limitation.

### Data Privacy Measures (REQ25)
Keycloak handles authentication, while JWT verification and
booking ownership checks restrict access to booking data.
HTTPS protects external communications.

Privacy limitations include cross-account check-in access,
the absence of automated data retention and deletion policies,
and the lack of a dedicated privacy notice.

### Ethical Analysis (REQ26)
Passenger information must be handled responsibly to prevent
identity theft, unauthorised disclosure and misuse. Only
necessary information should be collected. Access restrictions,
limited retention and transparent privacy notices help protect
passengers and maintain trust.

Reference:
https://commission.europa.eu/law/law-topic/data-protection/information-business-and-organisations/principles-gdpr_en