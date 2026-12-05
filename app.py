"""Entry script for `neutralino run` / `neutralino build` ([app].entry in app.toml).

The application lives in the `stt` package; `uv run stt` calls the same main().
"""

import sys

from stt.app import main

if __name__ == "__main__":
    sys.exit(main())
