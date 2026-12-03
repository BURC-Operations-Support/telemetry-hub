# Telemetry Hub repository guidance

- Follow the [BURC Software Engineering Standards](docs/engineering-standards.md) as authoritative repository-wide guidance.
- Follow [Telemetry Hub’s approved architecture](docs/architecture.md), approved ADRs, and existing interface contracts. Use the [ADR convention](docs/architecture.md#todos-and-architecture-decisions) for shared decisions.
- Use the relevant work package for [PostgreSQL](docs/work-packages/postgresql.md) or [blob storage](docs/work-packages/blob-storage.md). Keep dependencies explicit and preserve bootstrap resource ownership.
- Follow the [engineering and testing guidance](docs/architecture.md#engineering-and-testing). Use synthetic data and disposable infrastructure. Report actual verification results.
