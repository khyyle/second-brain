"""Frozen CLI and the internal module launches used by the backend supervisor."""

import multiprocessing
import runpy
import sys

MODULES = {
    "second_brain.django_config.server",
    "second_brain.apps.ingestion.worker",
    "second_brain.apps.compilation.worker",
    "second_brain.apps.inference.worker",
    "second_brain.apps.inference.server",
}


if __name__ == "__main__":
    multiprocessing.freeze_support()
    if sys.argv[1:2] == ["-m"]:
        # The frozen executable is not a general-purpose Python interpreter.
        if len(sys.argv) < 3 or sys.argv[2] not in MODULES:
            raise SystemExit("Unknown Second Brain process.")
        module = sys.argv[2]
        del sys.argv[1:3]
        runpy.run_module(module, run_name="__main__", alter_sys=True)
    else:
        from second_brain.cli import main

        main()
