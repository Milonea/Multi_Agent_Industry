import sys

if sys.version_info < (3, 10):
    raise SystemExit("agent_runtime requires Python 3.10 or newer; set MAI_PYTHON or use an absolute interpreter path")

from .cli import main

raise SystemExit(main())
