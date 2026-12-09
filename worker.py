"""V3 production entry point. V2 remains archived in legacy_worker.py."""
from v3_worker import main

if __name__ == "__main__":
    raise SystemExit(main())
