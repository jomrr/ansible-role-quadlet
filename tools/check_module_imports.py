"""Run static analysis with the same role-local module_utils namespace as AnsiballZ."""

import os
import subprocess
import sys
import tempfile
from pathlib import Path

import ansible


def main() -> int:
    """Expose the real sources without modifying the hook environment or shipping import stubs."""
    role = Path(__file__).resolve().parents[1]
    core = Path(ansible.__file__).parent
    with tempfile.TemporaryDirectory() as directory:
        package = Path(directory) / "ansible"
        utilities = package / "module_utils"
        utilities.mkdir(parents=True)
        for entry in core.iterdir():
            if entry.name != "module_utils":
                (package / entry.name).symlink_to(entry)
        for source in (
            *core.joinpath("module_utils").iterdir(),
            *role.joinpath("module_utils").glob("*.py"),
        ):
            (utilities / source.name).symlink_to(source)
        env = os.environ | {"PYTHONPATH": directory, "MYPYPATH": directory}
        return subprocess.run(sys.argv[1:], env=env, check=False).returncode


if __name__ == "__main__":
    sys.exit(main())
