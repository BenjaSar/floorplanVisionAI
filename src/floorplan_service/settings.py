"""Where the service finds things. Everything comes from the environment.

Paths have no defaults on purpose. A default adapter or input path is how a
release quietly runs against the wrong weights or the wrong pages, so a missing
variable fails at startup and names every variable that is missing.
"""

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping, Optional

ENV_ADAPTER_ROOT = "FLOORPLAN_ADAPTER_ROOT"
ENV_INPUT_ROOT = "FLOORPLAN_INPUT_ROOT"
ENV_RUNS_ROOT = "FLOORPLAN_RUNS_ROOT"
ENV_PIPELINE_ROOT = "FLOORPLAN_PIPELINE_ROOT"

REQUIRED_ENV = (ENV_ADAPTER_ROOT, ENV_INPUT_ROOT, ENV_RUNS_ROOT)

# src/floorplan_service/settings.py -> parents[2] is the repository root.
DEFAULT_PIPELINE_ROOT = Path(__file__).resolve().parents[2] / "preprocessing"
RELEASE_SCRIPT = Path("deploy") / "release.py"
VISUALIZE_SCRIPT = Path("scripts") / "visualize_bbox.py"
# visualize_bbox.py imports the pipeline package, which the container does not
# install; this is the directory that import is resolved from.
PIPELINE_SRC = Path("src")


class SettingsError(RuntimeError):
    """The environment does not describe a runnable service."""


class InputOutsideRoot(ValueError):
    """A requested input resolves to somewhere other than under the input root."""


@dataclass(frozen=True)
class Settings:
    pipeline_root: Path
    adapter_root: Path
    input_root: Path
    runs_root: Path

    @property
    def release_script(self) -> Path:
        return self.pipeline_root / RELEASE_SCRIPT

    @property
    def visualize_script(self) -> Path:
        return self.pipeline_root / VISUALIZE_SCRIPT

    @property
    def pipeline_src(self) -> Path:
        return self.pipeline_root / PIPELINE_SRC

    @classmethod
    def from_env(cls, env: Optional[Mapping[str, str]] = None) -> "Settings":
        env = os.environ if env is None else env
        missing = [name for name in REQUIRED_ENV if not env.get(name)]
        if missing:
            raise SettingsError(
                "missing required environment variable(s): " + ", ".join(missing)
            )
        return cls(
            pipeline_root=Path(env.get(ENV_PIPELINE_ROOT) or DEFAULT_PIPELINE_ROOT),
            adapter_root=Path(env[ENV_ADAPTER_ROOT]),
            input_root=Path(env[ENV_INPUT_ROOT]),
            runs_root=Path(env[ENV_RUNS_ROOT]),
        )

    def resolve_input(self, name: str) -> Path:
        """The directory `name` denotes under the input root, or raise.

        Resolved before it is compared, so `..`, an absolute name and a symlink
        that leaves the root all land outside it and are refused alike. The
        message carries the requested name only, never a server path.
        """
        root = self.input_root.resolve()
        candidate = (root / name).resolve()
        if not candidate.is_relative_to(root):
            raise InputOutsideRoot(f"input {name!r} is outside the input root")
        if not candidate.is_dir():
            raise FileNotFoundError(f"input {name!r} is not a directory under the input root")
        return candidate
