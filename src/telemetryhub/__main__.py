"""Run the installed package from the console script or python -m telemetryhub."""

from telemetryhub.cli import main

if __name__ == "__main__":
    raise SystemExit(main())
