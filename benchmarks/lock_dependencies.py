"""Снимок установленного resolver-окружения для Python 3.13/Linux (Docker)."""

import tomllib
from importlib.metadata import distribution
from pathlib import Path

from packaging.markers import default_environment
from packaging.requirements import Requirement
from packaging.utils import canonicalize_name

ROOT = Path(__file__).resolve().parent.parent


def closure(requirements: list[str]) -> dict[str, str]:
    environment: dict[str, str] = {str(key): str(value) for key, value in default_environment().items()}
    environment.update(sys_platform="linux", os_name="posix", platform_system="Linux", platform_machine="x86_64",
                       python_version="3.13", python_full_version="3.13.18")
    queue = [Requirement(item) for item in requirements]
    seen: set[tuple[str, tuple[str, ...]]] = set()
    versions: dict[str, str] = {}
    while queue:
        requirement = queue.pop()
        name = canonicalize_name(requirement.name)
        key = name, tuple(sorted(requirement.extras))
        if key in seen:
            continue
        seen.add(key)
        package = distribution(name)
        versions[name] = package.version
        for value in package.requires or ():
            child = Requirement(value)
            if child.marker is None or any(child.marker.evaluate({**environment, "extra": extra}) for extra in {"", *requirement.extras}):
                queue.append(child)
    return versions


def main() -> None:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    runtime = closure(project["dependencies"])
    development = closure(project["optional-dependencies"]["dev"])
    output = ROOT / "requirements"
    output.mkdir(exist_ok=True)
    header = "# Exact versions verified for the Python 3.13 Linux release image.\n"
    (output / "runtime.txt").write_text(header + "\n".join(f"{name}=={value}" for name, value in sorted(runtime.items())) + "\n", encoding="utf-8", newline="\n")
    (output / "test.txt").write_text(header + "-r runtime.txt\n" + "\n".join(f"{name}=={value}" for name, value in sorted(development.items()) if name not in runtime) + "\n", encoding="utf-8", newline="\n")


if __name__ == "__main__":
    main()
