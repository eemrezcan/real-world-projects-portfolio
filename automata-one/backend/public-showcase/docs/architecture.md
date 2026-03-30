# Architecture Overview

This document describes the public architecture shape of the project without exposing private source code.

## High-Level Layout

The backend follows a layered FastAPI structure:

- `routes`: HTTP entry points and response shaping
- `schemas`: request and response models
- `crud`: focused data-access helpers
- `services`: business rules and cross-domain workflows
- `models`: SQLAlchemy entities
- `db/core`: database session, settings, auth, and infrastructure helpers

The main application registers routers centrally and starts a background notification email worker through the app lifespan.

## Domain Map

| Domain | Responsibility |
| --- | --- |
| Auth | login, refresh, logout, invites, password flows |
| Catalog | systems, variants, subchildren, products, profiles, materials, remotes |
| Pricing | price lists, dealer pricing resolution, exchange rates |
| Cart | draft carts, foldering, system/product lines, approval workflows |
| Inventory | stock cards, manual movements, deductions, returns, reconciliation |
| Orders | lifecycle transitions, payments, notes, delivery, production tracking, versioning |
| Reporting | dashboard, finance, sales, backlog, customer and stock reporting |
| Notifications | in-app notifications, configs, email job processing |

## Request Flow

```mermaid
flowchart LR
    A[Client Apps] --> B[FastAPI Routers]
    B --> C[Auth and Dependency Layer]
    B --> D[Service Layer]
    D --> E[CRUD Layer]
    E --> F[(PostgreSQL)]
    D --> G[Notification Worker]
    D --> H[Static Media]
    G --> I[SMTP]
```

## Design Choices

### 1. Thin routes, thicker services

Route handlers mainly validate request shape, enforce access dependencies, and delegate to domain services. This helps keep the HTTP layer readable while allowing business logic to stay testable.

### 2. Catalog and operations in one backend

The same API surface supports both authoring flows and downstream operations. Catalog updates can affect pricing, cart freshness, inventory assumptions, and order detail views.

### 3. Explicit workflow domains

Instead of a single generic transaction model, the backend exposes separate domains for:

- draft carts
- approval state
- orders and versions
- inventory movements
- notifications
- reports

That separation makes it easier to reason about domain transitions and validation rules.

### 4. Migration-first evolution

The project carries a substantial Alembic history. That indicates continuous schema evolution rather than a static schema, which is typical for a real production backend.

## Representative Operational Flow

1. An authenticated dealer builds a cart from the catalog.
2. Pricing is resolved and stale states can be tracked after catalog changes.
3. Approval may trigger inventory-related resolution paths.
4. Approved work can move into order lifecycle flows.
5. Orders gain delivery, payment, production, note, and history records.
6. Reports and notifications reflect downstream operational state.

## Legacy Naming Note

Some internal files and tests still reference older `project` naming. The public API surface, however, is organized primarily around `cart` and `order` workflows.
