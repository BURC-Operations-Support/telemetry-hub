"""Process entry and command dispatch for Telemetry Hub."""

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

from telemetryhub import main as smoke
from telemetryhub.bootstrap import ServiceUnavailableError, bootstrap
from telemetryhub.config import ConfigError, load_config
from telemetryhub.environment import DeploymentEnvironmentError, resolve_environment
from telemetryhub.secrets import SecretsError, load_secrets


def _serve(config_path: Path) -> int:
    try:
        environment = resolve_environment()
        config = load_config(config_path)
        secrets = load_secrets()
    except (DeploymentEnvironmentError, ConfigError, SecretsError) as exc:
        # These loaders emit field and path diagnostics with no credential values.
        print(f"Telemetry Hub configuration error: {exc}", file=sys.stderr)
        return 1

    try:
        with bootstrap(environment=environment, config=config, secrets=secrets) as application:
            application.run()
    except ServiceUnavailableError:
        print(
            "Telemetry Hub service is unavailable until the API and application services are implemented.",
            file=sys.stderr,
        )
        return 1
    except KeyboardInterrupt:
        return 130
    except Exception:
        # Infrastructure exceptions may carry sensitive inputs.
        print("Telemetry Hub could not start, run, or shut down the service.", file=sys.stderr)
        return 1
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    """Dispatch process arguments and return the command's exit status."""
    parser = argparse.ArgumentParser(prog="telemetryhub")
    commands = parser.add_subparsers(dest="command")
    commands.add_parser("smoke", help="Check that the installed package starts")
    serve = commands.add_parser("serve", help="Run the telemetry service when available")
    serve.add_argument("--config", required=True, type=Path, help="Path to runtime settings YAML")

    args = parser.parse_args(argv)
    if args.command == "serve":
        return _serve(args.config)

    smoke()
    return 0
