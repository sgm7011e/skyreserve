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
flowchart TB
    Client([Client Browser]) -->|HTTPS| Ingress[NGINX Ingress Controller<br/>TLS + Path Routing]

    subgraph K3s["K3s Cluster — namespace: skyreserve (group-8-m7011e-ltu.se)"]
        Ingress -->|/| Frontend[Frontend<br/>React SPA · Deployed]
        Ingress -->|/api| Backend[Backend API<br/>Python FastAPI · Deployed]
        Ingress -->|keycloak subdomain| Keycloak[Keycloak<br/>OIDC / JWT Auth · Deployed]

        Frontend -->|REST / JSON| Backend
        Frontend <-->|OAuth2 / OIDC| Keycloak
        Backend -->|JWKS Token Validation| Keycloak

        Backend -->|SQL / TCP 5432| AppDB[(appdb<br/>PostgreSQL · Deployed)]
        Keycloak -->|SQL / TCP 5432| KCDB[(keycloakdb<br/>PostgreSQL · Deployed)]
    end

    Backend -->|HTTPS REST| Duffel[Duffel Flight API<br/>External]

    subgraph GitOps["CI/CD & GitOps (Active)"]
        GH[GitHub Actions] -->|Push Images| GHCR[GHCR Registry]
        Argo[Argo CD] -->|Auto-Sync Helm| K3s
        GHCR -.->|Pull Images| K3s
    end
