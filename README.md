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

## Architecture

> **Status:** All components shown below are **deployed and active** (no planned/unimplemented components).

```mermaid
---
config:
  flowchart:
    nodeSpacing: 70
    rankSpacing: 100
---
flowchart LR
    Client([Client Browser]) -->|HTTPS| Ingress[NGINX Ingress + TLS]

    subgraph K3s["K3s Cluster — namespace: skyreserve (group-8-m7011e-ltu.se)"]
        direction LR
        Ingress -->|/| Frontend[Frontend<br/>React SPA · Deployed]
        Ingress -->|/api| Backend[Backend API<br/>Python FastAPI · Deployed]
        Ingress -->|keycloak subdomain| Keycloak[Keycloak<br/>OIDC / JWT · Deployed]

        Backend -->|JWKS Token Check| Keycloak
        Backend -->|SQL :5432| AppDB[(appdb<br/>PostgreSQL · Deployed)]
        Keycloak -->|SQL :5432| KCDB[(keycloakdb<br/>PostgreSQL · Deployed)]
    end

    Backend -->|HTTPS REST| Duffel[Duffel Flight API<br/>External]

    subgraph GitOps["CI/CD & GitOps (Active)"]
        direction LR
        GH[GitHub Actions] -->|Push Images| GHCR[GHCR Registry]
        Argo[Argo CD] -->|Sync Helm Chart| Backend
        GHCR -.->|Pull Images| Backend
    end
