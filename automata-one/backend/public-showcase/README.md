# Automata One Backend Showcase

Private-source B2B backend for dealer-facing catalog, pricing, cart approval, inventory, and order operations.

> Source code is intentionally not included in this repository. The production codebase remains private because it contains company-specific business logic, internal workflows, and non-public domain models.

## Overview

Automata One is a FastAPI-based backend that supports the operational side of a manufacturing and dealer workflow. The platform brings together several domains in a single API surface:

- authentication and role-based access control
- dealer and customer management
- hierarchical product catalog management
- price list and exchange rate handling
- cart drafting, approval, and pricing synchronization
- order lifecycle, delivery, payment, and production tracking
- inventory movements and stock reconciliation
- notifications, activities, and reporting

This showcase repository exists to explain the project clearly without exposing private source code.

## Why This Project Matters

The system is not a simple CRUD backend. It combines multiple business-critical concerns that usually drift apart over time:

- a configurable catalog with nested system structures
- pricing logic that can become stale and must be re-synchronized safely
- approval flows that interact with inventory decisions
- order history, versioning, and downstream operational updates
- reporting and notification flows that depend on domain state changes

That combination made the project a strong exercise in API design, domain modeling, migration discipline, and test coverage.

## Core Capabilities

- JWT-based authentication with refresh-cookie flow
- role-aware admin and dealer permissions
- catalog APIs for systems, variants, subchildren, products, profiles, glass, remotes, and materials
- cart APIs for draft building, foldering, approval, and mixed system/product scenarios
- order APIs for status transitions, payments, notes, delivery, production progress, and change requests
- inventory APIs for stock cards, manual movements, deduction flows, and returns
- reporting APIs for dashboard, finance, sales, customer history, delivery timing, backlog, and stock visibility
- notification APIs plus an optional background email worker

## Tech Stack

- Python
- FastAPI
- SQLAlchemy
- PostgreSQL
- Alembic
- Pydantic
- Pytest
- Uvicorn

## Engineering Highlights

- Thin route layer with domain logic pushed into dedicated service modules
- Clear separation between models, schemas, CRUD helpers, services, and route handlers
- Migration-driven schema evolution with a large Alembic history
- Support for both operational workflows and reporting endpoints in one backend
- Contract and route tests around catalog, cart, order, lineage, and migration behavior
- Background worker support for notification email processing during app lifespan

## Project Docs

- [Architecture overview](docs/architecture.md)
- [API overview](docs/api-overview.md)
- [Contribution notes template](docs/contribution-notes.md)
- [Screenshot guidance](assets/README.md)

## Screenshots And Demo

You can strengthen this repository by adding a few redacted screenshots:

- Swagger or API docs landing page
- catalog browsing or system configuration flow
- cart or order detail flow
- reporting dashboard or finance summary

Put sanitized images in `assets/` and update this section with direct links once they are ready.

## Privacy Note

This repository intentionally excludes:

- application source code
- database migrations
- environment files
- production data
- customer-specific or company-specific operational rules

If you are reviewing this project for hiring or collaboration purposes, an architecture walkthrough and code discussion can be provided on request.
