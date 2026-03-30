# API Overview

This is a public-facing summary of the API shape. It is meant to communicate scope, not to reproduce the private source repository.

## Main API Areas

| Prefix | Purpose |
| --- | --- |
| `/api/auth` | authentication, refresh, logout, invite acceptance, password flows |
| `/api/dealers` | dealer onboarding and management |
| `/api/customers` | customer records and customer data access |
| `/api/customer-groups` | customer grouping and assignment |
| `/api/catalog` | managed catalog resources and browse helpers |
| `/api/systems` | system authoring, ordering, media, and publish state |
| `/api/system-variants` | variant management and related media |
| `/api/subchildren` and `/api/systems/{id}/subchildren` | nested catalog tree operations |
| `/catalog/*` | public catalog browsing endpoints |
| `/api/carts` | cart lifecycle, system lines, product lines, approval |
| `/api/cart-folders` | grouping carts for dealer workflows |
| `/api/orders` | order lifecycle, payment, note, delivery, production, versioning |
| `/api/inventory` | stock cards, movements, deductions, config |
| `/api/price-lists` | price list definitions and assignments |
| `/api/pricing` | dealer-facing price resolution endpoints |
| `/api/currency-rates` | exchange rate management |
| `/api/reports` | dashboard, finance, sales, backlog, stock reports |
| `/api/activities` | cross-entity activity feeds |
| `/api/notifications` | in-app notification flows and email job processing |
| `/api/me/*` | per-user settings such as profile image and PDF branding |

## Example Workflow Shape

### Authentication

- user signs in through `/api/auth/token`
- refresh flow rotates auth through `/api/auth/refresh`
- current user context is retrieved through `/api/auth/me`

### Catalog To Cart

- client browses systems and nested subchildren
- dealer or admin creates cart records
- system lines and product lines are added to the cart
- approval endpoints move the draft into the next workflow step

### Order Operations

- list and filter orders
- inspect role-aware detail payloads
- update status, delivery, payments, notes, and production progress
- inspect history, versions, and change requests

### Inventory Operations

- inspect stock items and movements
- create manual adjustments
- deduct stock for approved work
- restore stock on returns where applicable

## Public Review Guidance

For a portfolio repository, the most useful additions are:

- a few redacted screenshots
- a short API demo video
- a note explaining your personal scope on the project
- selected metrics only if they are accurate and safe to disclose
