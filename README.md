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
        Ingress -->|/| Frontend[Frontend<br/>Port 80 · Deployed]
        Ingress -->|/api, /health| Backend[Backend API<br/>Python 3.11 FastAPI :8000 · Deployed<br/>Flights · Bookings · Check-In]
        Ingress -->|keycloak subdomain| Keycloak[Keycloak 23.0<br/>OIDC / JWT · Deployed]

        Backend -->|JWKS RS256 Check| Keycloak
        Backend -->|SQL :5432| AppDB[(appdb<br/>PostgreSQL 16 · Deployed)]
        Keycloak -->|SQL :5432| KCDB[(keycloakdb<br/>PostgreSQL 16 · Deployed)]
    end

    Backend -->|HTTPS REST v2| Duffel[Duffel Flight API<br/>External]

    subgraph GitOps["CI/CD & GitOps (Active)"]
        direction LR
        GH[GitHub Actions] -->|Push SHA Images| GHCR[GHCR Registry]
        GH -->|Update values.yaml| Helm[Helm Chart]
        Argo[Argo CD] -->|Auto-Sync| Backend
        GHCR -.->|Pull Images| Backend
    end
