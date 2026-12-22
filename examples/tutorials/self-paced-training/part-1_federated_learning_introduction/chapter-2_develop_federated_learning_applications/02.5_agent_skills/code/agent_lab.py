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

"""Prepare the course exercises and interpret their generated files and measurements."""

import json
import os
import shutil
import subprocess
import sys
import tempfile
from html import escape
from pathlib import Path

from compare_runs import (
    RESULTS,
    CredentialInResult,
    compare_button,
    comparison_html,
    image_counts,
    prompt_comparison,
    read_output,
    read_result,
    round_metrics,
)
from pi_setup import DEFAULT_SANDBOX, DEFAULT_WORKSPACE, setup_pi

from nvflare.tool.agent.coding_agent_auth import redact, resolve_credentials, subprocess_env
from nvflare.tool.agent.coding_agent_harness import CLAUDE
from nvflare.tool.agent.coding_agent_runner import AgentApprovalRequired, require_cli
from nvflare.tool.agent.pi_auth import pi_signed_in
from nvflare.tool.notebook.agent_activity import panel_display, panel_print
from nvflare.tool.notebook.agent_prompt_panel import available_harnesses, run_with_activity, show_agent_buttons
from nvflare.tool.notebook.pi_sign_in import pi_sign_in_panel

CODE = Path(__file__).resolve().parent
SKILLS = next((p / "skills" for p in CODE.parents if (p / "skills/nvflare-shared/SKILL.md").is_file()), None)
SKILLS_INSTALLER = "skills@1.11.0"
# Preserve the host's list across reruns of the setup cell in this kernel.
_HOST_AGENTS = os.getenv("NVFLARE_NOTEBOOK_AGENTS")
EXERCISE_SKILLS = {
    "pytorch": "nvflare-convert-pytorch",
    "lightning": "nvflare-convert-lightning",
    "huggingface": "nvflare-convert-huggingface",
    "tabular": "nvflare-fed-stats",
    "image": "nvflare-fed-stats",
}


def show_agent_setup():
    """Check local commands. Only an explicit click can create a sandbox."""
    try:
        import ipywidgets as widgets
        from IPython.display import display
    except ImportError:
        print("Notebook controls need ipywidgets. Run %pip install ipywidgets in a cell, then restart the kernel.")
        return

    status = widgets.HTML()

    def refresh():
        labels = ", ".join(escape(h.label) for h in available_harnesses())
        status.value = (
            f"<b>Available buttons</b> · {labels}" if labels else "No agent commands found. See the setup help below."
        )

    refresh()
    enabled = {name.strip() for name in _HOST_AGENTS.split(",")} if _HOST_AGENTS is not None else None
    options = []
    feedback = widgets.HTML()
    reminder = "Rerun the prompt cell to refresh its buttons."
    if enabled is None:
        claude = widgets.Checkbox(
            description="Enable Claude Code",
            indent=False,
            value="claude" in os.getenv("NVFLARE_NOTEBOOK_AGENTS", "").split(","),
        )

        def toggle(change):
            if change["new"]:
                try:
                    require_cli(CLAUDE)
                except FileNotFoundError as exc:
                    claude.value = False
                    feedback.value = escape(str(exc))
                    return
                os.environ["NVFLARE_NOTEBOOK_AGENTS"] = "codex,devin,pi,claude"
            else:
                os.environ.pop("NVFLARE_NOTEBOOK_AGENTS", None)
            refresh()
            feedback.value = reminder

        claude.observe(toggle, names="value")
        options.append(claude)

    if os.name == "posix" and (enabled is None or "pi" in enabled):
        sandbox = widgets.Text(description="Pi sandbox", value=os.getenv("NVFLARE_PI_SANDBOX") or DEFAULT_SANDBOX)
        workspace = widgets.Text(
            description="Shared folder",
            value=os.getenv("NVFLARE_PI_WORKSPACE") or DEFAULT_WORKSPACE,
            style={"description_width": "initial"},
        )
        profile = widgets.Text(
            description="Profile", value=os.getenv("NVFLARE_PI_PROFILE", ""), placeholder="Optional Docker profile"
        )
        button = widgets.Button(description="Set up Pi")

        def prepare(_):
            button.disabled = True
            feedback.value = "Preparing Docker Sandbox and checking Pi…"
            try:
                agent = setup_pi(sandbox.value.strip(), workspace.value.strip(), profile.value.strip())
                os.environ.update(
                    NVFLARE_PI_SANDBOX=sandbox.value.strip(), NVFLARE_PI_WORKSPACE=str(agent.project_root)
                )
                refresh()
                if agent.credential_provider or pi_signed_in(sandbox.value.strip()):
                    feedback.value = "Pi found a login. Model access is checked on your first run. " + reminder
                else:
                    feedback.value = "Pi is installed. " + reminder + " Click Run with Pi to sign in."
            except (OSError, ValueError, RuntimeError) as exc:
                feedback.value = escape(str(exc))
            finally:
                button.disabled = False

        button.on_click(prepare)
        options.extend([sandbox, workspace, profile, button])
    if not options:
        display(status)
        return
    panel = widgets.Accordion(children=[widgets.VBox([*options, feedback])], selected_index=None)
    panel.set_title(0, "Claude Code and Pi" if enabled is None else "Pi in Docker Sandbox")
    display(widgets.VBox([status, panel]))


def _install_project_skills(folder):
    """Run the standard installer in the learner's project without changing the kernel directory."""
    project = Path(folder.strip()).expanduser()
    if not project.is_absolute() or not project.is_dir():
        raise ValueError("Enter the full path to an existing project folder on the Jupyter host.")
    if project.resolve() == Path.home().resolve():
        raise ValueError("Choose a project folder. Installing in your home directory would affect other projects.")
    if SKILLS is None:
        raise FileNotFoundError("Open this notebook in the complete NVFLARE checkout.")
    agents = available_harnesses(project)
    targets = ["claude-code" if h.name == "claude" else h.name for h in agents]
    if not targets:
        raise ValueError(
            "No enabled agent CLI for this folder. Check the kernel host setup. For Pi, choose a shared project."
        )
    flags = [arg for target in targets for arg in ("-a", target)]
    env = dict(subprocess_env(), npm_config_yes="true", NO_COLOR="1")
    npx = shutil.which("npx", path=env["PATH"])
    if not npx:
        raise FileNotFoundError("Install Node.js 22.20.0 or newer with npx on the Jupyter host and restart Jupyter.")

    print(f"Installing NVFLARE skills in {project} for {', '.join(targets)} with {SKILLS_INSTALLER} …", flush=True)
    for args in (["add", str(SKILLS), "--skill", "*", *flags, "-y"], ["list"]):
        result = subprocess.run(
            [npx, SKILLS_INSTALLER, *args],
            cwd=project,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            timeout=180,
        )
        if result.returncode:
            raise RuntimeError(f"npx {SKILLS_INSTALLER} {args[0]} failed.\n{result.stdout[-1500:]}")
        if args[0] == "list":
            print(result.stdout)
    # The host installer may not list a Pi executable installed only inside Docker.
    packages = list(SKILLS.glob("nvflare-*/SKILL.md"))
    for directory in sorted({h.skills_dir for h in agents}):
        installed = project / directory
        if not packages or not all((installed / p.parent.name / "SKILL.md").is_file() for p in packages):
            raise RuntimeError(f"Could not verify all NVFLARE skills in {installed}.")
        print(f"Verified {len(packages)} NVFLARE skills in {installed}.")


def show_skill_installer():
    """Display optional project setup. Only an explicit click runs npx."""
    import ipywidgets as widgets
    from IPython.display import display

    folder = widgets.Text(
        description="Project folder",
        placeholder="Full path to your project on the Jupyter host",
        style={"description_width": "initial"},
        layout=widgets.Layout(width="100%"),
    )
    button = widgets.Button(description="Install skills")
    output = widgets.Output()

    def install(_):
        button.disabled = True
        with output:
            output.clear_output(wait=True)
            try:
                _install_project_skills(folder.value)
            except (OSError, ValueError, RuntimeError, subprocess.TimeoutExpired) as exc:
                print(f"Project setup stopped. {exc}")
            finally:
                button.disabled = False

    button.on_click(install)
    display(widgets.VBox([folder, button, output]))


def _check_dependencies(exercise):
    """Check the local comparison environment before starting a potentially paid run."""
    if exercise == "huggingface":
        panel_print("Checking the Hugging Face Trainer and preparing the tiny DistilBERT checkpoint …", flush=True)
        folder = CODE / "reference/huggingface"
        check = (
            "import accelerate, nvflare.client.hf, job, train\n"
            "train.TextClassifier()\n"
            "train.AutoTokenizer.from_pretrained(train.checkpoint_dir())"
        )
        hint = (
            "Could not load the Hugging Face Trainer or the tiny DistilBERT checkpoint. "
            "In offline mode, check that the pinned model and tokenizer are in your Hugging Face cache. "
            'For missing packages, run %pip install "transformers>=4.46,<6" datasets accelerate '
        )
    else:
        panel_print("Checking KaggleHub, Pillow and MONAI. This can take up to 90 seconds …", flush=True)
        folder = CODE / "reference/image"
        check = "import kagglehub, PIL.Image, job"
        hint = (
            "Could not import the image dependencies or reference job. "
            'Run %pip install "kagglehub!=1.0.1" pillow torch==2.13.0 torchvision==0.28.0 monai==1.6.2 '
        )
    try:
        subprocess.run(
            [sys.executable, "-c", check],
            cwd=folder,
            env=subprocess_env(),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=90,
            check=True,
        )
    except subprocess.TimeoutExpired:
        raise RuntimeError(
            "Setup timed out. Check your Python environment and network, then retry. No agent started."
        ) from None
    except subprocess.CalledProcessError:
        raise RuntimeError(
            f"No agent started. {hint}in a new course notebook cell, then restart the kernel and rerun setup."
        ) from None


def _prepare(exercise, project):
    source = project / "source"
    if exercise in ("pytorch", "lightning", "huggingface"):
        source.mkdir()
        starter = CODE / exercise
        files = ["train.py", "model.py"]
        if exercise == "pytorch":
            files.append("prepare_data.py")
        elif exercise == "huggingface":
            # Copy only the original Trainer and inputs. Leave the solution and any local outputs behind.
            starter = CODE / "reference/huggingface"
            for site in ("site-1", "site-2"):
                (source / "data" / site).mkdir(parents=True)
                files.extend([f"data/{site}/train.jsonl", f"data/{site}/valid.jsonl"])
        for name in files:
            shutil.copyfile(starter / name, source / name)
    elif exercise == "tabular":
        panel_print("Downloading the public Adult training and test files.", flush=True)
        subprocess.run(
            [sys.executable, str(CODE / "download_data.py"), "--data_root_dir", str(project / "data")],
            check=True,
            env=subprocess_env(),
        )
        return {site: (project / "data" / site / "data.csv").read_bytes() for site in ("site-1", "site-2")}
    else:
        import kagglehub

        panel_print("Preparing the four image sites from KaggleHub.", flush=True)
        root = Path(kagglehub.dataset_download("tawsifurrahman/covid19-radiography-database"))
        inputs = {}
        for i, category in enumerate(("COVID", "Lung_Opacity", "Normal", "Viral Pneumonia"), 1):
            site = project / "data" / f"site-{i}"
            site.mkdir(parents=True)
            originals = []
            for image in sorted(root.rglob(f"{category}/images/*.png")):
                if image.is_file() and not image.is_symlink() and image.resolve().is_relative_to(root.resolve()):
                    shutil.copyfile(image, site / image.name)
                    originals.append({"image": str(image.resolve())})
            if not originals:
                raise FileNotFoundError(f"No images found for {category} in {root}")
            inputs[site.name] = json.dumps({"data": originals}).encode()
        return inputs


def _show_rounds(rows, exercise):
    expected = 3 if exercise == "pytorch" else 2
    if len(rows) != expected:
        panel_print(f"Recorded {len(rows)} rounds. The reference lesson uses {expected}. Check against your prompt.")
    for row in rows:
        if {site["name"] for site in row["sites"]} != {"site-1", "site-2"}:
            panel_print(
                f"Round {row['round'] + 1} has different sites from the reference lesson. Check against your prompt."
            )
        values = ", ".join(f"{name}={value}" for name, value in round_metrics(exercise, row).items())
        weights = ", ".join(f"{s['name']}={s.get('weight', '?')}" for s in row["sites"])
        panel_print(f"Round {row['round'] + 1} · {values} · weights: {weights}")


def _summarize_statistics(stats, exercise):
    # Use the comparison feature from the lesson. Image clients choose their own feature name.
    feature = "Age" if exercise == "tabular" else next(iter(stats))
    values = stats.get(feature, {})
    counts = values.get("count", {})
    sites = {"site-1", "site-2"} if exercise == "tabular" else {f"site-{i}" for i in range(1, 5)}
    expected = sites | {"Global"}
    if not expected.issubset(counts):
        panel_print(f"Missing reference counts for {feature}. Compare the results with your prompt.")
        return
    if exercise == "image":
        panel_print(" · ".join(f"{name}: {value}" for name, value in image_counts(values).items()))
    else:
        panel_print(f"{feature} · {len(sites)} sites · global counts: {counts['Global']}")
    histograms = values.get("histogram", {})
    sizes = {len(histograms.get(site, {}).get(split, [])) for site in expected for split in counts[site]}
    if 0 in sizes or len(sizes) != 1:
        panel_print("Missing or inconsistent histograms. Check your prompt and the privacy filter logs.")
    else:
        panel_print(f"Histogram bins: {sizes.pop()}")


RESULT_GUIDES = {
    "pytorch": (
        "Check which sites participated in each round. In the reference run, 200 images with a batch size of 32 "
        "give six full batches and one partial batch, or seven optimizer steps per local epoch. "
        "Round accuracy measures the model received before local training."
    ),
    "lightning": (
        "Compare val_acc and val_loss across runs. Round 1 evaluates the starting weights before training. "
        "With the same model and CIFAR-10 splits, these values should agree. In later rounds, the order in "
        "which site updates arrive can cause small rounding differences."
    ),
    "huggingface": (
        "Compare eval_loss and eval_accuracy at both sites. Each round evaluates the incoming model "
        "before training. With one validation sentence per site, a single prediction can change the average sharply."
    ),
    "tabular": "Inspect the Age distributions for both sites. Which summaries did the privacy filters withhold?",
    "image": "Subtract load failures from discovered files to find the readable images. Each contributes many pixels.",
}


def _show_results(project, exercise, credentials, *, on_first_run=None, inputs=None):
    from IPython.display import HTML

    folder = project if exercise in RESULTS else project / "source"
    files = [folder / "client.py", folder / "job.py"]
    if not all(p.is_file() for p in files):
        panel_print("Both client.py and job.py are needed for comparison. Check the project folder above.")
        return False
    try:
        for path in files:
            content = read_output(path, project, credentials)
            panel_display(HTML(comparison_html(exercise, path.name, content)))
        report = read_result(exercise, project / "workspace", credentials, optional=True)
    except CredentialInResult as exc:
        panel_print(str(exc))
        return False
    except (ValueError, OSError) as exc:
        panel_print(f"The agent finished. {redact(str(exc), credentials)}")
        return False

    if report:
        path, data = report
        panel_print("Unverified agent results. Only a successful local comparison is saved in prompt history.")
        if exercise in RESULTS:
            _summarize_statistics(data, exercise)
            content = json.dumps(data, indent=2)
        else:
            _show_rounds(data, exercise)
            content = "\n".join(json.dumps(row) for row in data)
        label = escape(str(path.relative_to(project)))
        preview = content[:32000] + ("\n… See the full file in the project." if len(content) > 32000 else "")
        panel_display(HTML(f"<details><summary>{label}</summary><pre>{escape(preview)}</pre></details>"))
        panel_print(RESULT_GUIDES[exercise])
    else:
        result = RESULTS.get(exercise, "round_metrics.jsonl")
        panel_print(f"No {result} found. Review both files, then click Run and compare to test them locally.")
    compare_button(project, exercise, on_first_run=on_first_run, credentials=credentials, inputs=inputs)
    return True


def run_exercise(exercise, harness, prompt):
    """Run one learner-selected conversion in a fresh project with the kernel's Python."""
    if not prompt.strip():
        raise ValueError("Enter a prompt before starting an agent.")
    skill = EXERCISE_SKILLS[exercise]
    if SKILLS is None:
        raise FileNotFoundError("Open the lesson in the complete NVFLARE checkout or extracted source ZIP.")
    for package in (skill, "nvflare-shared"):
        if not (SKILLS / package / "SKILL.md").is_file():
            raise FileNotFoundError(f"Missing skills/{package}/SKILL.md. Use the complete NVFLARE source tree.")
    require_cli(harness)
    if exercise in ("image", "huggingface"):
        _check_dependencies(exercise)
    parent = harness.project_root or Path.home()
    if harness.name == "devin" and not harness.project_root:
        # A single dedicated parent can be reviewed once in Devin's interactive CLI.
        parent = Path.home() / "nvflare-devin"
        parent.mkdir(mode=0o700, exist_ok=True)
        panel_print(
            "If Devin blocks the folder, run `cd ~/nvflare-devin && devin` on the Jupyter host to review workspace trust."
        )
    project = Path(tempfile.mkdtemp(prefix=f"nvflare-{exercise}-", dir=parent))
    panel_print(
        f"Preparing {project}\nKeep this folder for comparison. Delete it when you finish reviewing the run.",
        flush=True,
    )
    inputs = _prepare(exercise, project)
    skill_dir = project / harness.skills_dir
    # Keep cross-skill references available, like the project-level npx installation.
    for entry in SKILLS.glob("nvflare-*/SKILL.md"):
        shutil.copytree(
            entry.parent, skill_dir / entry.parent.name, ignore=shutil.ignore_patterns("__pycache__", "evals")
        )
    panel_print("NVFLARE skills are ready. Starting the agent.", flush=True)
    credentials = resolve_credentials(harness.name, harness.credential_provider)

    # CLI success does not prove a subprocess succeeded. Only record a checked local comparison.
    def record(metrics):
        return _record_run(exercise, harness.name, redact(prompt, credentials), metrics)

    try:
        run_with_activity(
            prompt,
            harness=harness,
            project_dir=project,
            simulator_workspace=project / "workspace",
            credentials=credentials,
        )
    except AgentApprovalRequired as exc:
        # The CLI may have written both files before requesting permission to run them.
        panel_print(f"{exc} Any files below are unverified. Review them before running locally.")
        _show_results(project, exercise, credentials, on_first_run=record, inputs=inputs)
        return None

    if _show_results(project, exercise, credentials, on_first_run=record, inputs=inputs):
        return project


# Keep the previous measurement when the learner edits and reruns a prompt cell.
_previous_runs = {}


def _record_run(exercise, name, prompt, metrics):
    previous = _previous_runs.get(exercise)
    current = (name, redact(prompt), metrics)
    _previous_runs[exercise] = current
    if previous:
        return redact(prompt_comparison(previous, current))
    return ""


def _show_controls(exercise, prompt, harnesses):
    pi_name = os.getenv("NVFLARE_PI_SANDBOX")

    def submit(harness):
        if harnesses is None and harness.name == "pi":
            # The learner can sign in after displaying the buttons. Refresh only
            # the original sandbox and never start Docker during Run All.
            current = next((h for h in available_harnesses() if h.name == "pi"), None)
            if (
                current is None
                or current.project_root != harness.project_root
                or pi_name != os.getenv("NVFLARE_PI_SANDBOX")
            ):
                panel_print("Pi setup changed. Rerun the prompt cell to refresh the buttons.")
                return
            harness = current
            if harness.credential_provider is None:
                panel_print(f"Checking Pi sign-in in {pi_name}…", flush=True)
                if not pi_signed_in(pi_name):
                    panel_display(pi_sign_in_panel(pi_name, harness.project_root))
                    return
        run_exercise(exercise, harness, prompt)

    show_agent_buttons(submit, harnesses)


def convert_pytorch(prompt, *, harnesses=None):
    _show_controls("pytorch", prompt, harnesses)


def convert_lightning(prompt, *, harnesses=None):
    _show_controls("lightning", prompt, harnesses)


def convert_huggingface(prompt, *, harnesses=None):
    _show_controls("huggingface", prompt, harnesses)


def analyze_tabular_data(prompt, *, harnesses=None):
    _show_controls("tabular", prompt, harnesses)


def analyze_images(prompt, *, harnesses=None):
    _show_controls("image", prompt, harnesses)
