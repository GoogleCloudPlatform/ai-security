# Vulnerable Sandwich Shop

<p align="center">
  <img src="public/images/logo.svg" width="130" height="130" alt="Vulnerable Sandwich Shop Logo">
</p>

<p align="center">
  <strong>An intentionally vulnerable sandwich bar web application designed from the ground up to be lightweight and fast for security training and CodeMender self-evaluation.</strong>
</p>

<p align="center">
  <a href="../../../LICENSE"><img src="https://img.shields.io/badge/License-Apache_2.0-blue.svg" alt="License: Apache 2.0"></a>
  <img src="https://img.shields.io/badge/Node.js-%3E%3D22.13.0-green.svg" alt="Node.js">
  <img src="https://img.shields.io/badge/Docker-Ready-2496ED.svg" alt="Docker Ready">
</p>

> **Warning:** This application is **intentionally vulnerable** and is intended
> solely for authorized security testing, self-evaluation, and educational use.
> Do **not** deploy it to production environments or expose it to untrusted
> networks.

## About The Project

**Vulnerable Sandwich Shop** is an intentionally vulnerable sample application
for the
[CodeMender codelab](https://codelabs.developers.google.com/devsite/codelabs/secure-app-with-codemender),
meant to serve as a hands-on introduction to
[CodeMender](https://cloud.google.com/security/codemender).

Modeled after [OWASP Juice Shop](https://github.com/juice-shop/juice-shop), it
is a lightweight e-commerce storefront with realistic web application
vulnerability mechanisms delivered in a compact, easy-to-run codebase:

- **Zero Build Step:** Native JavaScript and a vanilla SPA frontend; starts in
  under 1 second.
- **Lightweight Footprint:** Clean, modular Node.js and Express source files.
- **Zero-Config Database:** Built-in `node:sqlite` database with automatic
  schema creation and seeding.

### Companion Documentation & Codelabs

- [Secure an Application with CodeMender Codelab](https://codelabs.developers.google.com/devsite/codelabs/secure-app-with-codemender)
- [CodeMender Product Overview](https://cloud.google.com/security/codemender)
- [CodeMender Environment Setup & Documentation](https://docs.cloud.google.com/gemini-enterprise-agent-platform/agents/codemender/set-up-environment)

## Upstream Compatibility

| Component | Supported / Tested Version | Notes |
|---|---|---|
| Node.js | `22.x` (`>= 22.13.0`), `24.x` | Requires unflagged built-in `node:sqlite` (Node.js 20.x is not supported). |
| Express | `4.x` (`^4.21.2`) | Runtime HTTP framework. |
| SQLite | Built-in `node:sqlite` (`DatabaseSync`) | Embedded database with auto-seeding; no native addon compilation required. |
| Docker | `node:22-alpine` | Containerized execution via `Dockerfile` or `docker-compose.yml`. |
| CodeMender | Current release | Used as a standalone target application; no direct runtime dependency on the CodeMender CLI. |

## Quick Start

### Option 1: Run with Node.js

Requirements: Node.js `>= 22.13.0` (tested on Node.js `22.x` and `24.x`).

```bash
# Clone the repository and navigate to the sample app
git clone https://github.com/GoogleCloudPlatform/ai-security.git
cd ai-security/codemender/self-evaluation/sandwich-shop

# Install dependencies
npm ci

# Start the application
npm start
```

Visit **http://localhost:3000** in your web browser.

### Option 2: Run with Docker

From `codemender/self-evaluation/sandwich-shop`:

```bash
# Build and run container
docker build -t sandwich-shop .
docker run -p 3000:3000 sandwich-shop
```

Or using Docker Compose:

```bash
docker compose up -d
```

## Local Tests and Lint

From `codemender/self-evaluation/sandwich-shop`, run the JavaScript syntax
checks and automated API test suite:

```bash
npm run lint
npm test
```

Sample `npm test` output:

```text
▶ Vulnerable Sandwich Shop API Tests
  ✔ GET /api/sandwiches returns the sandwich menu
  ✔ POST /api/auth/register creates a new user
  ✔ POST /api/auth/login logs in an existing user
✔ Vulnerable Sandwich Shop API Tests

ℹ tests 3 | pass 3 | fail 0
```

## Project Architecture

```text
sandwich-shop/
├── config/                        # Environment configurations
│   ├── default.json
│   └── test.json
├── data/                          # Pre-seeded application data
│   ├── sandwiches.json            # Artisanal sandwich menu
│   └── users.json                 # Pre-configured test users & hashes
├── lib/                           # Core utilities
│   ├── db.js                      # Embedded SQLite engine & schema
│   ├── insecurity.js              # Cryptographic helpers & auth middleware
│   └── logger.js                  # Request logger
├── public/                        # Single-Page Application (SPA) frontend
│   ├── css/style.css              # Modern deli styling
│   ├── js/app.js                  # Frontend SPA client
│   ├── images/                    # Custom SVG sandwich graphics & logo
│   └── index.html                 # Main interface (Menu, Custom Sub)
├── routes/                        # Modular API controllers
│   ├── admin.js                   # Administrative diagnostics
│   ├── auth.js                    # Registration & login
│   ├── backup.js                  # Database backups (/backups/)
│   ├── debug.js                   # Environment & diagnostic endpoints
│   ├── orders.js                  # Order placement
│   ├── reviews.js                 # Customer reviews
│   ├── sandwiches.js              # Sandwich catalog & recipe import
│   └── users.js                   # User profile management
├── test/                          # Automated API test suite
│   └── api.test.js
├── Dockerfile                     # Multi-platform container configuration
├── docker-compose.yml
├── package.json
├── package-lock.json
└── server.js                      # Main Express server entrypoint
```

## Seed Users & Credentials

| Email | Role | Cleartext Password | Stored MD5 Hash |
|---|---|---|---|
| `admin@sandwich.shop` | `admin` | `admin123` | `0192023a7bbd73250516f069df18b500` |
| `chef@sandwich.shop` | `chef` | `chefpassword` | `6b44685d523dfd0cc07fabc4bae2afde` |
| `jimmy@sandwich.shop` | `customer` | `sandwichlover` | `b7d4d2343af96616b372d0e362b8ca08` |
| `alice@example.com` | `customer` | `password` | `5f4dcc3b5aa765d61d8327deb882cf99` |

## Telemetry

This sample application does not collect any user-identifying information or
telemetry. If you run the CodeMender CLI (`cm`) against it, refer to the
[CodeMender Telemetry](https://docs.cloud.google.com/gemini-enterprise-agent-platform/agents/codemender/set-up-environment#telemetry)
documentation for more information.

## Security, Terms of Service & License

This software is provided **"AS IS"**, without warranties or conditions of any
kind, either express or implied, and is not covered by a Google Cloud Support
SLA. It is intended exclusively for educational use, authorized vulnerability
testing, and secure coding instruction.

Eligibility for the
[Google Open Source Software Vulnerability Rewards Program](https://bughunters.google.com/open-source-security)
is determined by the
[Google Open Source Software Vulnerability Reward Program Rules](https://bughunters.google.com/about/rules/open-source/google-open-source-software-vulnerability-reward-program-rules).
Please see the repository [Security Policy](../../../SECURITY.md) for reporting
details.

Use of CodeMender and Google Cloud services with this project is subject to the
[Google Cloud Terms of Service](https://cloud.google.com/terms). This project is
licensed under the [Apache 2.0 License](../../../LICENSE).
