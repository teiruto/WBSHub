import argparse
import os
from pathlib import Path


if __name__ == "__main__":
    parser = argparse.ArgumentParser(prog="WBSHub")
    parser.add_argument("--home", type=Path, help="Use a separate data directory")
    parser.add_argument("--demo", action="store_true", help="Seed demo data in an empty workspace")
    args = parser.parse_args()

    local_data = Path(os.environ.get("LOCALAPPDATA") or Path.home())
    data_home = args.home or local_data / "WBSHub"
    # Resolve the shared application's storage configuration only after isolating it.
    for key in list(os.environ):
        if key.upper().startswith("WBSHUB_"):
            del os.environ[key]
    os.environ["WBSHUB_HOME"] = str(data_home.expanduser().resolve())

    from wbshub.ui.wbs_app import main

    main(demo=args.demo)
