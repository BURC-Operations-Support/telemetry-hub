# Telemetry Hub

Telemetry Hub is the Boston University Robotics Club (BURC) project for collecting, storing, and using robotics telemetry. It is intended to support robot experiments, testing, and operations through an on-premises system that can distribute computing and storage across multiple machines.

**Available today** — a Python 3.14 package, a Docker Compose development environment with PostgreSQL 18, a database connectivity probe, typed configuration and secret loaders, and CI for quality checks, Python distributions, and runtime images. The runtime executable supports a packaging smoke check and a service command that validates inputs. The telemetry service itself is still unavailable.

**Planned** — a long-running application with explicit composition and runtime settings wired into its services, telemetry ingestion and APIs, PostgreSQL persistence, blob storage, serialization, and distributed communications. The ThinkPad is intended as the initial application and API host. An OptiPlex, Raspberry Pi compute modules, and available SSDs and HDDs may host database services, blob storage, auxiliary computation, or redundancy. Hardware capabilities, physical placement, redundancy, and recovery guarantees remain to be established. Production infrastructure endpoints will need to be configurable across hosts.

## Get started

Install Git, Make, Docker with a running Linux container engine, Docker Compose v2 with `up --wait`, and Docker Buildx. Initial builds need access to container registries, Ubuntu package repositories, and Python tooling and package downloads. The development image supplies Ubuntu 26.04, Python 3.14, and uv. The repository uses Psycopg, PyYAML, pytest, Ruff, and Pyright. Host Python and uv are optional for the Docker workflow. Host runs of the archive validation tests also require Bash, tar, jq, and sha256sum.

```bash
git clone https://github.com/BURC-Operations-Support/telemetry-hub.git
cd telemetry-hub
make help
make setup
make check
```

`make setup` creates a local `.env` if needed, builds the development image, waits for PostgreSQL, installs locked dependencies, verifies database connectivity, and runs lint and type checks. `make check` adds formatting and pytest checks. The default pytest selection covers unit and architecture tests.

### Developer commands

Run these commands from the repository root. `make` opens the same self-contained command reference as `make help`.

| Command | Purpose |
| --- | --- |
| `make init-env` | Create `.env` from `.env.example` when absent. |
| `make setup` | Build and verify the local development environment. |
| `make test` / `make lint` | Run pytest or Ruff lint respectively. |
| `make test-postgres` | Run PostgreSQL integration tests in an isolated, disposable Compose project. |
| `make format` | Rewrite Python files with Ruff. Review the resulting diff. |
| `make check` | Check formatting, lint, types, and tests. |
| `make reset-environment` | Rebuild and check the development environment while retaining the database volume. |
| `make verify-build` | Build a wheel and sdist, smoke-test the installed wheel from a temporary directory, and copy the distributions to `dist/`. |
| `make ci` | Run the development, database, quality, and distribution checks used in GitHub Actions. |
| `make verify-runtime` | Build and run the runtime image locally. Set `PLATFORM=linux/amd64` or `PLATFORM=linux/arm64` to request a platform supported by the local builder. Set `RUNTIME_IMAGE` to override `telemetryhub:local`. |

Compose commands stop the `dev` and `postgres` services they bring up, including on check failures. Services that were already running are left running after validation. Compose may recreate them if their configuration or image changed. `docker compose stop` stops services while keeping data. **Destructive:** `docker compose down --volumes` deletes this project's named PostgreSQL volume and its data. Ordinary Make targets preserve the volume.

### PostgreSQL and configuration

The [PostgreSQL work package](docs/work-packages/postgresql.md) describes the client workspace, approved boundaries, and contributor milestones. Run service-free unit tests with `uv run --locked pytest` on a host with Python 3.14 and uv. Use `make test-postgres` for the opt-in disposable database test.

Compose starts `postgres:18-alpine` with a health check and a named `postgres_data` volume. Inside Compose, `dev` connects to `postgres:5432`. Host tools can connect to the published development endpoint, `127.0.0.1:5433`. These addresses describe local development only.

`.env.example` documents `POSTGRES_USER`, `POSTGRES_PASSWORD`, and `POSTGRES_DB` for local development. Compose supplies `POSTGRES_HOST` and `POSTGRES_PORT` to `dev`. The standalone Python probe reads those five variables from its process environment. For host execution, export the values explicitly and use the host endpoint. Keep real credentials out of Git, Docker build arguments, and command output. `.env` is ignored by Git and excluded from builds. The example credentials are for disposable development databases.

`telemetryhub` and `telemetryhub smoke` print `Hello from telemetry-hub!` and exit successfully. The smoke check needs no settings, credentials, deployment identity, or database.

`telemetryhub serve --config PATH` resolves `TELEMETRY_ENV`, loads the selected YAML and PostgreSQL credentials, and passes the validated inputs to the composition root. Set the variables below before invoking it. With valid inputs it currently reports that the service is unavailable and exits with status 1. Invalid settings also return 1, and CLI usage errors return 2. The standalone PostgreSQL probe continues to use its original environment variables directly.

#### Runtime settings contracts

| Concept | Contract |
| --- | --- |
| Build profile | Docker's `development` and `runtime` targets produce images with different contents. `TELEMETRY_BUILD_PROFILE` remains image metadata. Its existing values are `development` and `production` respectively. |
| Deployment environment | `resolve_environment()` requires an explicit `TELEMETRY_ENV` of `local`, `test`, or `production` when called. It is independent of the build profile. The same runtime image can run in each environment. |
| Application configuration | `load_config(path=None, *, environ=None)` loads non-secret settings. Pass a path explicitly to load YAML, such as the starter `config.yaml`. A supplied path must exist. |
| Application secrets | `load_secrets(*, environ=None)` requires `POSTGRES_USER` and `POSTGRES_PASSWORD` from the runtime environment. The environment is the initial provisioning mechanism. A future bootstrap can introduce another source while providing the same credential type to the adapter. |

| YAML field | Environment override | Default and validation |
| --- | --- | --- |
| `postgres.host` | `POSTGRES_HOST` | Required nonblank string. Use the remote service's DNS name or address for multi-host deployments. |
| `postgres.port` | `POSTGRES_PORT` | `5432`. Integer from 1 to 65535. |
| `postgres.database` | `POSTGRES_DB` | Required nonblank string. |
| `postgres.connect_timeout` | `POSTGRES_CONNECT_TIMEOUT` | `5` seconds. Positive integer, at most 2147483647. |

Environment overrides take precedence over explicit YAML values, which take precedence over defaults. A supplied YAML file must contain a mapping. YAML uses safe parsing and rejects unknown fields, duplicate keys, and invalid values, including invalid YAML values that an environment override would otherwise replace. Use ASCII decimal digits for numeric environment overrides, and YAML integers for numeric YAML fields. Empty environment overrides are invalid. Load errors identify the field or file location. Passing an explicit environment mapping replaces access to the process environment, including when the mapping is empty.

For local Compose use, the existing settings and example credentials supply the required values. For host execution, set `POSTGRES_HOST` and `POSTGRES_PORT` to the local published endpoint described above, and supply `POSTGRES_DB`, `POSTGRES_USER`, and `POSTGRES_PASSWORD` in the process environment. For a multi-host deployment, set the host, port, and database in an explicitly selected YAML file or use the corresponding runtime environment variables. No loader discovers configuration files or loads `.env` directly.

Keep credentials out of YAML, tracked files, images, and logs. There are no generated or fallback credentials. Both credential fields are omitted from `repr`. Avoid serializing credential dataclasses or logging their field values. The loaders and validators raise `ConfigError`, `SecretsError`, or `DeploymentEnvironmentError` for their respective input errors.

The CLI resolves settings and credentials at the process boundary. Future adapter wiring will pass `config.postgres` and `secrets.postgres` directly into the PostgreSQL constructor. See the logical component diagram, lifecycle, and contributor ownership in the [application architecture](docs/architecture.md).

### Development and runtime images

Compose explicitly selects the Dockerfile's `development` stage, mounts the checkout, and provides uv and development tooling. The `builder` stage installs locked production dependencies and builds and installs the wheel. The `runtime` stage copies the installed environment and interpreter and executes the installed package from `/app` as a non-root user. It omits the source checkout, uv, Git, and development dependencies.

## Continuous integration and GHCR

Pull requests and pushes to `main` run `make ci`, upload the wheel and sdist as the `telemetryhub-dist` Actions artifact, and build and smoke-test the runtime image on native Linux AMD64 and ARM64 runners. Pull requests use read-only repository permissions. After successful validation on `main`, the serialized publication job downloads the two image archives and their metadata from that run. Before writing to GHCR, it checks the archived configuration digests and loads both images to verify their local identities, platforms, and source revision against the smoke-test records. Runtime artifacts are retained for one day. If they expire, rerun all jobs to regenerate them before publishing.

The publisher uses `GITHUB_TOKEN` with job-scoped `packages: write`. Docker pushes the tested images to GHCR. The job verifies each registry manifest still refers to the tested image configuration, then uses regctl to create an explicit OCI index referencing those manifests by digest. This preserves platform manifests, including Docker Schema 2 manifests. It reads the index back to verify the exact AMD64 and ARM64 references and the required OCI source and revision annotations before considering `latest`.

The package is `ghcr.io/burc-operations-support/telemetry-hub`. The multi-platform tag is `sha-<full-commit-sha>`. The corresponding `-amd64` and `-arm64` tags identify its platform images. `latest` advances only to a verified build of the same commit or a descendant of the published revision. Missing revision metadata or ambiguous ancestry requires maintainer review. Rebuilding the same commit can produce different validated bytes and update the same SHA tag. Deploy by registry digest when the exact image matters, for example `ghcr.io/burc-operations-support/telemetry-hub@sha256:<index-digest>`.

If GHCR denies publication, a package or organization administrator should confirm that its policy allows package creation and that this repository has write access under the package's **Manage Actions access** settings if the package already exists. Deployment users also need read access for a private package. [GitHub Container registry documentation](https://docs.github.com/en/packages/working-with-a-github-packages-registry/working-with-the-container-registry)

### Pull and smoke-test on the deployment ThinkPad

Use Docker on the host. If the package is private, authenticate with a GitHub account that has read access and an organization-approved classic personal access token with `read:packages`. Authorize it for organization SSO if required. Supply the token through standard input using your shell's secret handling, then clear it from the environment. This token is for a host pull. CI uses its own `GITHUB_TOKEN`.

```bash
printf '%s' "$GHCR_READ_TOKEN" | docker login ghcr.io --username "$GITHUB_USERNAME" --password-stdin
unset GHCR_READ_TOKEN
```

```bash
docker pull ghcr.io/burc-operations-support/telemetry-hub:latest
docker image inspect --format '{{.Os}}/{{.Architecture}}' ghcr.io/burc-operations-support/telemetry-hub:latest
docker run --rm --network none ghcr.io/burc-operations-support/telemetry-hub:latest
```

For a specific commit, substitute its full SHA in `docker pull ghcr.io/burc-operations-support/telemetry-hub:sha-<full-commit-sha>` and use that tag in the inspect and run commands. Inspect prints the image architecture Docker selected. The expected smoke result is the greeting and exit code zero. The current image has no persistent process, listener, or database dependency.

## Repository map and contributing

| Path | Role |
| --- | --- |
| `src/telemetryhub/` | Installed Python package, smoke entry point, and application scaffolding |
| `tests/` | Python tests |
| `docs/engineering-standards.md` | BURC standards, engineering review, and definition of done |
| `docs/architecture.md` | Logical architecture, lifecycle, contributor ownership, and test conventions |
| `docs/work-packages/` | Contributor assignments and acceptance criteria |
| `docs/infrastructure/` | Physical infrastructure workspace and inventory template |
| `scripts/` | Platform and PostgreSQL connectivity checks |
| `pyproject.toml`, `uv.lock` | Package metadata and locked dependencies |
| `Dockerfile`, `compose.yaml`, `Makefile` | Image stages, development services, and contributor commands |
| `.github/workflows/ci.yaml` | Quality gates, runtime validation, and GHCR publication |

The [blob storage work package](docs/work-packages/blob-storage.md) defines the design assignment and its architect-led logical design dependencies. The workspace is `src/telemetryhub/infrastructure/blob_storage/`. The architect-owned Group A stream interface and acceptance suite define immutable logical UUIDs, idempotent upload requests and original content metadata. [Group B](docs/work-packages/blob-storage-group-b.md) adds durable acknowledgment, persistent idempotency, independently configured logical namespaces and fail-closed reopening, with separate [deployment qualification](docs/work-packages/blob-storage-group-b-qualification.md) for container replacement, host reboot and physical power loss. [Group C](docs/work-packages/blob-storage-group-c.md) specifies concurrent access, linearizability and atomic publication, with routine and extended verification and mandatory [independent-host qualification](docs/work-packages/blob-storage-group-c-qualification.md). Concrete backend investigation and implementation remain contributor-owned. Start with the [blob contributor guide](docs/work-packages/blob-storage-contributor.md) and [architectural rationale](docs/adr/0002-blob-storage-group-a.md#rationale-and-trade-offs). See the [engineering and testing guide](docs/architecture.md#engineering-and-testing) for TDD and review expectations.

The [distributed infrastructure work package](docs/work-packages/distributed-infrastructure.md) covers physical inventory, topology, deployment, and operations in coordination with the PostgreSQL and blob storage contributors. The lead architect owns logical telemetry and audit semantics. [Infrastructure workspace](docs/infrastructure/README.md)

Apply the [BURC Software Engineering Standards](docs/engineering-standards.md), including the review questions and definition of done.

Work on a focused branch and keep changes within the agreed component boundary. Run `make check` before opening a pull request. Run `make ci` for changes to packaging or the database development environment, and `make verify-runtime` for changes to the Dockerfile or entry point. Include relevant test results, operational changes, and contract decisions in the pull request.

### Troubleshooting

- **Docker cannot connect.** Start the Docker engine and check `docker version`, `docker compose version`, and `docker buildx version`.
- **Port 5433 is occupied.** Check existing processes and Compose projects. Use an available local port through a Compose override if needed. Keep the internal service endpoint at `postgres:5432`.
- **Database authentication fails after changing `.env`.** PostgreSQL initialization settings apply to an empty data directory. Use the existing database credentials or a separate Compose project with its own volume and an alternate host port. Preserve data you need.
- **A run fails during startup.** Check `docker compose ps -a` and `docker compose logs dev postgres`. Use `docker compose config --quiet` to validate configuration without dumping interpolated credentials.
- **An image pull is denied or the tag is missing.** Confirm package read access, authenticate if needed, and verify the successful main publication in GitHub Actions. A PR check creates no GHCR tag.


### Integration test supervision

Group C runs inside reusable [test process supervision](docs/verification-infrastructure.md) with independently enforced lifecycle deadlines and owned POSIX process-group cleanup. The guide provides self-test and Group C commands, watchdog configuration, diagnosis and contributor ownership responsibilities. [ADR 0005](docs/adr/0005-test-process-supervision.md) records the approved architecture. Concrete backend and independent-host qualification remain outstanding.


### Blob storage fault handling

[Group D](docs/work-packages/blob-storage-group-d.md) specifies interrupted writes, uncertain acknowledgement, stream faults, integrity verification, explicit failure classification and diagnostic behavior. Its routine and extended suites use the existing test supervisor and contributor-owned genuine fault adapter. [Distributed interruption qualification](docs/work-packages/blob-storage-group-d-qualification.md) remains outstanding with the concrete backend.


### Application security

[Group E](docs/work-packages/blob-storage-group-e.md) provides reusable authentication and authorization protocols and a namespace-bound application service that checks permission before invoking internal blob storage. [ADR 0007](docs/adr/0007-blob-storage-group-e.md) records the approved boundaries. Production startup remains unavailable pending real security and application composition. The enforcement tests use isolated substitutes for authentication, policy, storage and logging.
