# Copyright (c) 2026, NVIDIA CORPORATION.  All rights reserved.
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Prepare an isolated Pi workspace only on an explicit request from the learner."""

import json
import re
import shutil
import subprocess
from importlib.resources import files
from pathlib import Path

from nvflare.tool.agent.coding_agent_auth import subprocess_env
from nvflare.tool.agent.coding_agent_harness import pi_sandbox

DEFAULT_SANDBOX = "nvflare-pi"
DEFAULT_WORKSPACE = "~/nvflare-pi"
_GUARD = "/opt/nvflare-pi-scope.ts"


def setup_pi(name=DEFAULT_SANDBOX, folder=DEFAULT_WORKSPACE, profile=""):
    """Create or reuse a sandbox without changing its login or overwriting existing files."""
    env = subprocess_env()
    sbx = shutil.which("sbx", path=env["PATH"])
    if not sbx:
        raise FileNotFoundError("Install Docker Sandboxes on the Jupyter host to use Pi.")
    root = Path(folder).expanduser()
    if (
        not root.is_absolute()
        or ":" in str(root)
        or root.is_symlink()
        or Path.home().resolve().is_relative_to(root.resolve())
    ):
        raise ValueError("Choose an absolute path to a dedicated Pi folder.")
    root = root.resolve()
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9.-]+", name):
        raise ValueError("Use a Docker sandbox name with letters, digits, dots or hyphens.")

    def run(*args, data=None):
        return subprocess.run(
            [sbx, *args], input=data or b"", cwd=Path.home(), env=env, capture_output=True, timeout=180, check=True
        ).stdout

    try:
        boxes = json.loads(run("ls", "--json"))["sandboxes"]
        box = next((item for item in boxes if item["name"] == name), None)
        if box:
            if box.get("workspaces") != [str(root)] or not root.is_dir():
                raise ValueError(
                    "This sandbox shares a different folder. Check the name and folder or choose a new name."
                )
        else:
            if root.exists() and (not root.is_dir() or any(root.iterdir())):
                raise ValueError("Choose an empty folder for a new sandbox. Docker will share its contents.")
            root.mkdir(mode=0o700, parents=True, exist_ok=True)
            options = ["--profile", profile] if profile else []
            run("create", "--name", name, "--skills", "off", *options, "shell", str(root))
        run(
            "exec",
            "-w",
            "/tmp",
            name,
            "sh",
            "-ec",
            "command -v pi || npm install -g --ignore-scripts @earendil-works/pi-coding-agent@0.85.0",
        )
        guard = files("nvflare.tool.agent").joinpath("pi_scope.ts").read_bytes()
        # Never replace an existing guard or follow a symlink in the sandbox.
        run(
            "exec",
            "-i",
            "-w",
            "/tmp",
            "-u",
            "root",
            name,
            "sh",
            "-ec",
            'test ! -L "$1"; if test -e "$1"; then cmp -s "$1" -; else set -C; cat > "$1"; chmod 644 "$1"; fi',
            "sh",
            _GUARD,
            data=guard,
        )
        run("exec", "-w", str(root), name, "sh", "-ec", "command -v timeout && pi --version")
    except subprocess.CalledProcessError as exc:
        if b"--profile is required" in (exc.stderr or b""):
            raise RuntimeError("Docker requires a profile. Enter your approved profile and try again.") from None
        raise RuntimeError(
            f"Pi setup stopped during sbx {exc.cmd[1]}. Check Docker, the Pi installation and the file guard."
        ) from None
    except subprocess.TimeoutExpired:
        raise RuntimeError("Pi setup timed out. Check Docker before retrying.") from None
    return pi_sandbox(name, root)
