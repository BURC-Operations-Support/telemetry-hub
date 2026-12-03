# Telemetry Hub repository guidance

- Follow the [BURC Software Engineering Standards](docs/engineering-standards.md) as authoritative repository-wide guidance.
- Follow [Telemetry Hub’s approved architecture](docs/architecture.md), approved ADRs, and existing interface contracts. Use the [ADR convention](docs/architecture.md#todos-and-architecture-decisions) for shared decisions.
- Use the relevant work package for [PostgreSQL](docs/work-packages/postgresql.md), [blob storage](docs/work-packages/blob-storage.md), or [distributed infrastructure](docs/work-packages/distributed-infrastructure.md). Keep dependencies explicit and preserve bootstrap resource ownership.
- Follow the [engineering and testing guidance](docs/architecture.md#engineering-and-testing). Use synthetic data and disposable infrastructure. Report actual verification results.
