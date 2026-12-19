"""Allow ``python -m freefall_opencode_bridge``."""

from .cli import main

if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
