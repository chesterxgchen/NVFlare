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

import importlib.metadata
import importlib.util
import json
import os
import re
import subprocess
import sys
import textwrap
from dataclasses import replace
from pathlib import Path
from unittest.mock import ANY, Mock, patch

import pytest

import nvflare
from nvflare.tool.agent.coding_agent_harness import CLAUDE, CODEX, DEVIN, AgentHarness, pi_sandbox

COURSE = (
    Path(__file__).resolve().parents[3]
    / "examples/tutorials/self-paced-training/part-1_federated_learning_introduction"
)
APPLICATIONS = COURSE / "chapter-2_develop_federated_learning_applications"
CODE = APPLICATIONS / "02.5_agent_skills/code"


def load_module(name):
    spec = importlib.util.spec_from_file_location(name, CODE / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def lab(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(CODE))
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("NVFLARE_NOTEBOOK_AGENTS", "codex,claude")
    module = load_module("agent_lab")
    monkeypatch.setattr(module.shutil, "which", Mock(return_value="/mock/cli"))
    monkeypatch.setattr(module.subprocess, "Popen", Mock(side_effect=AssertionError("unexpected process")))
    return module


@pytest.mark.parametrize(
    "provider,exercise,folder,skill",
    [
        (CODEX, "pytorch", ".agents", "nvflare-convert-pytorch"),
        (CLAUDE, "lightning", ".claude", "nvflare-convert-lightning"),
    ],
)
def test_new_projects_start_with_the_course_inputs(lab, provider, exercise, folder, skill, monkeypatch, tmp_path):
    monkeypatch.setattr(lab, "_show_results", Mock(return_value=True))
    invoke = Mock()
    monkeypatch.setattr(lab, "run_with_activity", invoke)
    first = lab.run_exercise(exercise, provider, "My exercise")
    (first / "source/client.py").write_text("stale")
    current = lab.run_exercise(exercise, provider, "My exercise")
    assert first != current and current.parent == tmp_path
    project = current
    invoke.assert_called_with(
        "My exercise", harness=provider, project_dir=project, simulator_workspace=project / "workspace", credentials=ANY
    )
    installed = project / folder / "skills"
    packages = {path.parent.name for path in installed.glob("*/SKILL.md")}
    assert {skill, "nvflare-shared", "nvflare-convert-huggingface"} <= packages
    assert packages == {path.parent.name for path in lab.SKILLS.glob("nvflare-*/SKILL.md")}
    assert not list(installed.glob("*/evals"))
    source = project / "source"
    assert not (source / "client.py").exists() and not (source / "job.py").exists()
    if exercise == "pytorch":
        reference = (
            COURSE
            / "chapter-1_running_federated_learning_applications/01.2_convert_deep_learning_to_federated_learning/code"
        )
        for filename in ("train.py", "model.py", "prepare_data.py"):
            assert (source / filename).read_bytes() == (reference / filename).read_bytes()
    else:
        reference = APPLICATIONS / "02.2_convert_torch_lightning_to_federated_learning/code"
        assert (source / "model.py").read_bytes() == (reference / "model.py").read_bytes()
        assert "import nvflare" not in (source / "train.py").read_text()
    lab._show_results.assert_called_with(project, exercise, ANY, on_first_run=ANY, inputs=None)


def test_huggingface_conversion_and_reference_start_with_the_same_inputs(lab, monkeypatch, tmp_path):
    compare = load_module("compare_runs")
    monkeypatch.setattr(lab.subprocess, "run", Mock())
    monkeypatch.setattr(lab, "_show_results", Mock(return_value=True))
    monkeypatch.setattr(lab, "run_with_activity", Mock())
    project = lab.run_exercise("huggingface", CODEX, "Convert my Trainer")
    assert lab.subprocess.run.call_args.kwargs["cwd"] == CODE / "reference/huggingface"
    assert (project / ".agents/skills/nvflare-convert-huggingface/SKILL.md").is_file()
    source = project / "source"
    assert not (source / "client.py").exists() and not (source / "job.py").exists()
    assert "import nvflare" not in (source / "train.py").read_text()
    original = Path(__file__).resolve().parents[3] / "examples/hello-world/agent-skills/huggingface-conversion/source"
    for split in ("train.jsonl", "valid.jsonl"):
        rows = (original / split).read_text().splitlines()
        for i, site in enumerate(("site-1", "site-2")):
            assert (source / "data" / site / split).read_text().splitlines() == rows[i::2]

    # Edits to a generated project cannot change the hand-written baseline.
    (source / "train.py").write_text("edited")
    (source / "data/site-1/train.jsonl").write_text("edited")
    reference = tmp_path / "manual"
    assert compare._reference_command("huggingface", project, reference) == []
    for name in ("train.py", "model.py", "data/site-1/train.jsonl"):
        assert (reference / name).read_bytes() == (CODE / "reference/huggingface" / name).read_bytes()
    client = (reference / "client.py").read_text()
    assert "import nvflare.client.hf as flare" in client
    assert client.index("flare.patch(trainer)") < client.index("trainer.evaluate()") < client.index("trainer.train()")


@pytest.mark.parametrize("flag", ["HF_HUB_OFFLINE", "TRANSFORMERS_OFFLINE"])
def test_huggingface_offline_setup_uses_only_local_files(lab, monkeypatch, tmp_path, flag):
    hub = Mock()
    hub.hf_hub_download.return_value = str(tmp_path / "config.json")
    monkeypatch.setitem(lab.sys.modules, "huggingface_hub", hub)
    monkeypatch.setitem(lab.sys.modules, "transformers", Mock())
    monkeypatch.setenv("HF_HUB_OFFLINE", "0")
    monkeypatch.setenv("TRANSFORMERS_OFFLINE", "0")
    monkeypatch.setenv(flag, "yes")
    model = load_module("reference/huggingface/model")
    assert model.checkpoint_dir() == tmp_path
    for call in hub.hf_hub_download.call_args_list:
        assert call.kwargs["local_files_only"] is True and call.kwargs["token"] is False


def test_huggingface_setup_failure_stops_before_agent_launch(lab, monkeypatch, tmp_path):
    check = Mock(side_effect=subprocess.CalledProcessError(1, "check"))
    monkeypatch.setattr(lab.subprocess, "run", check)
    monkeypatch.setattr(lab, "resolve_credentials", Mock())
    monkeypatch.setattr(lab, "run_with_activity", Mock())
    with pytest.raises(RuntimeError, match="No agent started.*DistilBERT.*%pip install"):
        lab.run_exercise("huggingface", CODEX, "Convert my Trainer")
    assert "nvflare.client.hf" in check.call_args.args[0][-1] and check.call_args.kwargs["timeout"] > 0
    lab.resolve_credentials.assert_not_called()
    lab.run_with_activity.assert_not_called()
    assert not list(tmp_path.iterdir())


def test_lightning_model_initialization_is_reproducible_and_preserves_rng():
    torch = pytest.importorskip("torch")
    pytest.importorskip("pytorch_lightning")
    model = load_module("lightning/model")
    with torch.random.fork_rng(devices=[]):
        torch.random.default_generator.manual_seed(11)
        first = model.LitNet().state_dict()
        torch.random.default_generator.manual_seed(42)
        before = torch.get_rng_state()
        second = model.LitNet().state_dict()
        assert torch.equal(before, torch.get_rng_state())
    assert first.keys() == second.keys()
    assert all(torch.equal(value, second[key]) for key, value in first.items())


@pytest.mark.parametrize("failure", [subprocess.CalledProcessError(1, "check"), subprocess.TimeoutExpired("check", 90)])
def test_image_import_failure_stops_before_download_or_credentials(lab, monkeypatch, tmp_path, failure):
    monkeypatch.setenv("CODEX_API_KEY", "secret")
    check = Mock(side_effect=failure)
    monkeypatch.setattr(lab.subprocess, "run", check)
    for name in ("_prepare", "resolve_credentials", "run_with_activity"):
        monkeypatch.setattr(lab, name, Mock())
    with pytest.raises(RuntimeError, match="No agent started") as error:
        lab.run_exercise("image", CODEX, "Compare the image sites")
    assert check.call_args.args[0] == [lab.sys.executable, "-c", "import kagglehub, PIL.Image, job"]
    options = check.call_args.kwargs
    assert options["cwd"] == CODE / "reference/image" and options["check"] and options["timeout"] > 0
    assert "CODEX_API_KEY" not in options["env"]
    lab._prepare.assert_not_called()
    lab.resolve_credentials.assert_not_called()
    lab.run_with_activity.assert_not_called()
    assert not list(tmp_path.iterdir())
    if isinstance(failure, subprocess.CalledProcessError):
        command = '%pip install "kagglehub!=1.0.1" pillow torch==2.13.0 torchvision==0.28.0 monai==1.6.2'
        assert command in str(error.value)
        cells = json.loads((CODE.parent / "agent_skills.ipynb").read_text())["cells"]
        heading = next("".join(cell["source"]) for cell in cells if cell["id"] == "image-heading")
        assert command in heading


def test_missing_cli_stops_before_download(lab, monkeypatch):
    monkeypatch.setattr(lab.shutil, "which", Mock(return_value=None))
    prepare = Mock()
    monkeypatch.setattr(lab, "_prepare", prepare)
    with pytest.raises(FileNotFoundError, match="claude CLI"):
        lab.run_exercise("image", CLAUDE, "Check images")
    prepare.assert_not_called()


@pytest.mark.parametrize("missing", ["nvflare-fed-stats", "nvflare-shared"])
def test_missing_skill_stops_before_download_or_agent_call(lab, monkeypatch, tmp_path, missing):
    skills = tmp_path / "skills"
    for name in ("nvflare-shared", "nvflare-fed-stats"):
        if name != missing:
            (skills / name).mkdir(parents=True)
            (skills / name / "SKILL.md").touch()
    monkeypatch.setattr(lab, "SKILLS", skills)
    prepare = Mock()
    monkeypatch.setattr(lab, "_prepare", prepare)
    with pytest.raises(FileNotFoundError, match=missing):
        lab.run_exercise("image", CODEX, "Check images")
    prepare.assert_not_called()


def test_agent_failure_reports_status_without_reading_results(lab, monkeypatch):
    monkeypatch.setattr(lab, "_show_results", Mock(return_value=True))
    monkeypatch.setattr(lab, "run_with_activity", Mock(side_effect=RuntimeError("exited with status 1")))
    with pytest.raises(RuntimeError, match="exited with status 1"):
        lab.run_exercise("pytorch", CODEX, "Check PyTorch")
    lab._show_results.assert_not_called()


@pytest.mark.parametrize("complete", [False, True])
def test_devin_blocked_after_edits_allows_review_but_no_automatic_run(lab, monkeypatch, capsys, complete):
    monkeypatch.setitem(lab.sys.modules, "IPython.display", Mock())
    monkeypatch.setattr(lab, "compare_button", Mock())

    def generate(prompt, *, project_dir, **kwargs):
        (project_dir / "source/client.py").write_text("pass")
        if complete:
            (project_dir / "source/job.py").write_text("pass")
        raise lab.AgentApprovalRequired("Devin needs approval.")

    monkeypatch.setattr(lab, "run_with_activity", generate)
    assert lab.run_exercise("pytorch", DEVIN, "Convert") is None
    message = capsys.readouterr().out
    assert "Devin needs approval" in message and "unverified" in message
    assert ("Run and compare" in message) == complete
    assert lab.compare_button.call_count == int(complete)
    assert "pytorch" not in lab._previous_runs
    if complete:
        record = lab.compare_button.call_args.kwargs["on_first_run"]
        assert not record({"accuracy": "70%"})
        comparison = lab._record_run("pytorch", "devin", "Another conversion", {"accuracy": "20%"})
        assert "Convert" in comparison and "70%" in comparison and "20%" in comparison
    lab.subprocess.Popen.assert_not_called()


def test_compare_custom_runs_to_lesson_without_failing_on_prompt_changes(lab, capsys):
    import compare_runs as compare

    row = json.dumps({"round": 0, "sites": [{"name": "site-1"}], "aggregated_metrics": [{"name": "acc", "value": 0.5}]})
    lab._show_rounds(compare.parse_rounds("pytorch", row), "pytorch")
    output = capsys.readouterr().out
    assert "reference lesson uses 3" in output and "different sites" in output
    with pytest.raises(ValueError, match="Missing round metrics"):
        compare.parse_rounds("pytorch", row + "\n" + row)


def test_empty_prompt_stops_before_preparation(lab, tmp_path):
    with pytest.raises(ValueError, match="Enter a prompt"):
        lab.run_exercise("image", CLAUDE, " \n ")
    assert not list(tmp_path.iterdir())


def test_notebook_separates_getting_started_from_optional_project_installation(lab):
    cells = json.loads((CODE.parent / "agent_skills.ipynb").read_text())["cells"]
    sources = {cell["id"]: "".join(cell["source"]) for cell in cells}
    quick_start = sources["quick-start"]
    assert cells[1]["id"] == "quick-start" and len(re.findall(r"^[1-4]\. ", quick_start, re.MULTILINE)) == 4
    assert "2.10.0" in quick_start and "`main`" in quick_start
    assert "Terminal" not in sources["how-to-run"] and "pip install" not in sources["how-to-run"]
    assert "codex login" in sources["auth"] and "claude auth login" in sources["auth"]
    assert "sign_in_to_pi" not in sources["api-key"]
    assert "Use existing login" in sources["auth"] and "Enter API key" in sources["auth"]
    assert all(not line.strip() or line.startswith("#") for line in sources["api-key"].splitlines())
    assert list(sources).index("image") < list(sources).index("install-skills")
    setup = sources["install-skills"]
    assert re.fullmatch(r"skills@\d+\.\d+\.\d+", lab.SKILLS_INSTALLER)
    assert "pip install -e" in setup and f"npx {lab.SKILLS_INSTALLER} list" in setup and "nvflare-shared" in setup
    command = next(line for line in setup.splitlines() if line.startswith(f"npx {lab.SKILLS_INSTALLER} add "))
    assert "--skill '*'" in command and "-a codex" in command and "-a claude-code" in command
    assert "-a pi" in command and "-a devin" in command


@pytest.mark.skipif(os.name != "posix", reason="Pi requires a POSIX host")
def test_in_cell_agent_setup_is_opt_in_and_validates_pi_before_applying(lab, monkeypatch, tmp_path):
    widgets = Mock()
    widgets.Button.side_effect = lambda **kw: Mock(**kw)
    widgets.Checkbox.side_effect = widgets.Text.side_effect = widgets.HTML.side_effect = lambda **kw: Mock(**kw)
    monkeypatch.setitem(lab.sys.modules, "ipywidgets", widgets)
    monkeypatch.setitem(lab.sys.modules, "IPython.display", Mock())
    for name in ("NVFLARE_NOTEBOOK_AGENTS", "NVFLARE_PI_SANDBOX", "NVFLARE_PI_WORKSPACE", "NVFLARE_PI_PROFILE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(lab, "_HOST_AGENTS", None)
    lab.show_agent_setup()
    claude, sandbox, folder, profile, button, message = widgets.VBox.call_args_list[0].args[0]
    assert not claude.value and sandbox.value == "nvflare-pi" and folder.value == "~/nvflare-pi"
    assert [h.name for h in lab.available_harnesses()] == ["codex", "devin"]
    toggle = claude.observe.call_args.args[0]
    toggle({"new": True})
    assert [h.name for h in lab.available_harnesses()] == ["codex", "claude", "devin"]
    lab.show_agent_setup()
    assert widgets.VBox.call_args_list[-2].args[0][0].value is True
    toggle({"new": False})
    # Only Set up Pi can start Docker. Failed setup must leave discovery unchanged.
    mock_setup = Mock(side_effect=ValueError("different folder"))
    monkeypatch.setattr(lab, "setup_pi", mock_setup)
    login = Mock(side_effect=[False, True])
    monkeypatch.setattr(lab, "pi_signed_in", login)
    click = button.on_click.call_args.args[0]
    click(button)
    mock_setup.assert_called_once_with("nvflare-pi", "~/nvflare-pi", "")
    assert "different folder" in message.value and not button.disabled
    login.assert_not_called()
    assert "NVFLARE_PI_SANDBOX" not in os.environ
    sandbox.value, folder.value, profile.value = "course", str(tmp_path / "shared"), "example"
    Path(folder.value).mkdir()
    mock_setup.side_effect = None
    mock_setup.return_value = pi_sandbox("course", folder.value)
    # Restore the test environment even when Pi adds previously unset keys.
    with patch.dict(os.environ):
        click(button)
        mock_setup.assert_called_with("course", folder.value, "example")
        assert [h.name for h in lab.available_harnesses()] == ["codex", "devin", "pi"]
        login.assert_called_once_with("course")
        assert "Run with Pi to sign in" in message.value and not button.disabled
        click(button)
        assert "found a login" in message.value and "sign_in_to_pi()" not in message.value
    lab.subprocess.Popen.assert_not_called()


@pytest.mark.parametrize("existing", [False, True])
def test_pi_setup_creates_or_reuses_a_dedicated_sandbox(lab, monkeypatch, tmp_path, existing):
    root = tmp_path / "nvflare-pi"
    boxes = []
    if existing:
        root.mkdir()
        boxes.append({"name": "nvflare-pi", "workspaces": [str(root)]})
    run = Mock(return_value=Mock(stdout=json.dumps({"sandboxes": boxes}).encode()))
    monkeypatch.setattr(lab.subprocess, "run", run)
    monkeypatch.setenv("NVIDIA_API_KEY", "private")
    agent = lab.setup_pi(profile="example")
    assert agent.project_root == root and root.is_dir()
    commands = [c.args[0] for c in run.call_args_list]
    assert commands[0] == ["/mock/cli", "ls", "--json"]
    creates = [c for c in commands if c[1] == "create"]
    if existing:
        assert not creates
    else:
        assert len(creates) == 1 and creates[0][-2:] == ["shell", str(root)] and "example" in creates[0]
    assert all(c.kwargs["timeout"] > 0 and "NVIDIA_API_KEY" not in c.kwargs["env"] for c in run.call_args_list)
    assert any(c.kwargs["input"].startswith(b"// Copyright") and "root" in c.args[0] for c in run.call_args_list)
    assert not any("auth.json" in arg for c in commands for arg in c)


def test_pi_setup_rejects_mismatched_or_unsafe_mounts(lab, monkeypatch, tmp_path):
    run = Mock(return_value=Mock(stdout=b'{"sandboxes":[]}'))
    monkeypatch.setattr(lab.subprocess, "run", run)
    for name, folder in [("--cloud", tmp_path / "box"), ("course", tmp_path), ("course", "relative"), ("course", "/")]:
        with pytest.raises(ValueError):
            lab.setup_pi(name, str(folder))
    run.assert_not_called()
    root = tmp_path / "shared"
    root.mkdir()
    (root / "private.txt").touch()
    with pytest.raises(ValueError, match="empty"):
        lab.setup_pi("course", str(root))
    run.return_value.stdout = b'{"sandboxes":[{"name":"course","workspaces":["/elsewhere"]}]}'
    with pytest.raises(ValueError, match="different"):
        lab.setup_pi("course", str(root))
    assert all(c.args[0][1:] == ["ls", "--json"] for c in run.call_args_list)


def test_agent_setup_respects_explicit_host_selection(lab, monkeypatch):
    widgets = Mock()
    monkeypatch.setitem(lab.sys.modules, "ipywidgets", widgets)
    monkeypatch.setitem(lab.sys.modules, "IPython.display", Mock())
    lab.show_agent_setup()
    widgets.Checkbox.assert_not_called()
    widgets.Text.assert_not_called()
    assert os.environ["NVFLARE_NOTEBOOK_AGENTS"] == "codex,claude"
    lab.subprocess.Popen.assert_not_called()


@pytest.mark.parametrize("installed", ["nvflare", "nvflare-nightly", None])
def test_setup_displays_distribution_version_when_available(lab, monkeypatch, capsys, installed):
    def version(package):
        if package == installed:
            return "2.10.0.dev261219"
        raise importlib.metadata.PackageNotFoundError(package)

    monkeypatch.setattr(importlib.metadata, "version", version)
    monkeypatch.setattr(nvflare, "__version__", "0+unknown")
    monkeypatch.setitem(lab.sys.modules, "agent_lab", lab)
    monkeypatch.setattr(lab, "show_agent_setup", Mock())
    monkeypatch.setattr(lab.sys, "path", list(lab.sys.path))
    cells = json.loads((CODE.parent / "agent_skills.ipynb").read_text())["cells"]
    setup = next(cell for cell in cells if cell["id"] == "setup")
    exec("".join(setup["source"]), {})
    lab.show_agent_setup.assert_called_once_with()
    output = capsys.readouterr().out
    if installed:
        assert f"{installed} 2.10.0.dev261219" in output and "0+unknown" not in output
    else:
        assert "0+unknown" in output
    lab.subprocess.Popen.assert_not_called()


def test_run_all_only_displays_the_project_installer(lab, monkeypatch):
    notebook = json.loads((CODE.parent / "agent_skills.ipynb").read_text())
    cell = next(c for c in notebook["cells"] if c["id"] == "project-installer")
    show = Mock()
    monkeypatch.setitem(lab.sys.modules, "agent_lab", lab)
    monkeypatch.setattr(lab, "show_skill_installer", show)
    exec("".join(cell["source"]), {})
    show.assert_called_once_with()
    lab.subprocess.Popen.assert_not_called()


def test_project_installer_runs_add_then_list_in_selected_folder(lab, monkeypatch, tmp_path, capsys):
    project = tmp_path / "my training project"
    project.mkdir()
    keys = {"OPENAI_API_KEY", "CODEX_API_KEY", "ANTHROPIC_API_KEY", "AWS_SECRET_ACCESS_KEY", "DATABASE_URL"}
    for key in keys:
        monkeypatch.setenv(key, "private")
    for folder in (".agents", ".claude"):
        for package in lab.SKILLS.glob("nvflare-*/SKILL.md"):
            dest = project / folder / "skills" / package.parent.name
            dest.mkdir(parents=True)
            (dest / "SKILL.md").touch()
    run = Mock(return_value=Mock(returncode=0, stdout="nvflare-shared"))
    monkeypatch.setattr(lab.subprocess, "run", run)
    lab._install_project_skills(str(project))
    assert [c.args[0] for c in run.call_args_list] == [
        [
            "/mock/cli",
            lab.SKILLS_INSTALLER,
            "add",
            str(lab.SKILLS),
            "--skill",
            "*",
            "-a",
            "codex",
            "-a",
            "claude-code",
            "-y",
        ],
        ["/mock/cli", lab.SKILLS_INSTALLER, "list"],
    ]
    assert all(c.kwargs["cwd"] == project for c in run.call_args_list)
    assert all(keys.isdisjoint(c.kwargs["env"]) for c in run.call_args_list)
    assert "nvflare-shared" in capsys.readouterr().out


def test_project_installer_checks_folder_and_stops_on_install_failure(lab, monkeypatch, tmp_path):
    run = Mock(return_value=Mock(returncode=1, stdout="install error"))
    monkeypatch.setattr(lab.subprocess, "run", run)
    for folder in ("", ".", str(tmp_path), str(tmp_path / "missing")):
        with pytest.raises(ValueError):
            lab._install_project_skills(folder)
    run.assert_not_called()
    project = tmp_path / "project"
    project.mkdir()
    with pytest.raises(RuntimeError, match="install error"):
        lab._install_project_skills(str(project))
    run.assert_called_once()


def test_notebook_describes_inputs_without_requiring_skill_selection():
    cells = json.loads((CODE.parent / "agent_skills.ipynb").read_text())["cells"]
    guide = next("".join(cell["source"]) for cell in cells if cell["id"] == "what-you-provide")
    for example in ("PyTorch", "Lightning", "Hugging Face", "tabular data", "images"):
        assert example in guide
    text = "".join(line for cell in cells for line in cell["source"])
    assert "SKILL.md" not in text and "Use When" not in text


def test_notebook_explains_starters_before_prompt_and_withholds_results(lab):
    cells = json.loads((CODE.parent / "agent_skills.ipynb").read_text())["cells"]
    sources = {cell["id"]: "".join(cell["source"]) for cell in cells}
    for exercise in lab.EXERCISE_SKILLS:
        heading = f"{exercise}-heading"
        assert list(sources).index(heading) < list(sources).index(exercise)
        assert "**The problem.**" in sources[heading] and "**The data.**" in sources[heading]
        if exercise in ("pytorch", "lightning", "huggingface"):
            folder = CODE / "reference" if exercise == "huggingface" else CODE
            starter = (folder / exercise / "train.py").read_text()
            snippets = re.findall(r"```python\n(.*?)```", sources[heading], re.DOTALL)
            assert snippets
            for snippet in snippets:
                assert (
                    textwrap.indent(snippet, "    ").strip() in starter
                    or textwrap.indent(snippet, "        ").strip() in starter
                )
    all_text = "\n".join(sources.values())
    assert "lambda" not in all_text and "run_exercise(" not in all_text
    assert "Check the results" not in all_text and "seven optimizer steps" not in all_text


def test_visible_prompts_are_sent_verbatim_only_on_click(lab, monkeypatch, tmp_path):
    callbacks = []
    runner = Mock(return_value=tmp_path)
    monkeypatch.setattr(lab, "show_agent_buttons", lambda submit, harnesses: callbacks.append(submit))
    monkeypatch.setattr(lab, "run_exercise", runner)
    notebook = json.loads((CODE.parent / "agent_skills.ipynb").read_text())
    exercises = {cell["id"]: "".join(cell["source"]) for cell in notebook["cells"] if cell["id"] in lab.EXERCISE_SKILLS}
    assert set(exercises) == set(lab.EXERCISE_SKILLS)
    for exercise, source in exercises.items():
        inputs = "./source" if exercise in ("pytorch", "lightning", "huggingface") else "./data"
        assert inputs in source and "NVFLARE" in source
        assert "nvflare-" not in source and "SKILL.md" not in source
        exec(source, vars(lab))
    runner.assert_not_called()
    assert len(callbacks) == 5
    for (exercise, source), click in zip(exercises.items(), callbacks):
        prompt = source.split('"""')[1]
        click(CODEX)
        runner.assert_called_with(exercise, CODEX, prompt)
        edited = f"My own instructions for {exercise}"
        exec(source.replace(prompt, edited), vars(lab))
        callbacks[-1](CLAUDE)
        runner.assert_called_with(exercise, CLAUDE, edited)


def test_pi_click_checks_login_before_download_and_refreshes_after_sign_in(lab, monkeypatch, tmp_path):
    monkeypatch.setenv("NVFLARE_PI_SANDBOX", "course")
    workspace = tmp_path / "shared"
    workspace.mkdir()
    original = pi_sandbox("course", workspace)
    session = replace(original, credential_provider=Mock())
    monkeypatch.setattr(lab, "show_agent_buttons", Mock())
    monkeypatch.setattr(lab, "available_harnesses", Mock(side_effect=[(original,), (session,), (original,)]))
    monkeypatch.setattr(lab, "pi_signed_in", Mock(side_effect=[False, True]))
    monkeypatch.setattr(lab, "pi_sign_in_panel", Mock())
    monkeypatch.setattr(lab, "panel_display", Mock())
    monkeypatch.setattr(lab, "run_exercise", Mock(return_value=None))
    lab.analyze_tabular_data("Compute statistics")
    click = lab.show_agent_buttons.call_args.args[0]
    lab.pi_signed_in.assert_not_called()
    click(original)
    lab.run_exercise.assert_not_called()
    lab.pi_sign_in_panel.assert_called_once_with("course", workspace.resolve())
    lab.panel_display.assert_called_once_with(lab.pi_sign_in_panel.return_value)
    click(original)
    lab.pi_signed_in.assert_called_once_with("course")
    lab.run_exercise.assert_called_once_with("tabular", session, "Compute statistics")
    click(original)
    lab.run_exercise.assert_called_with("tabular", original, "Compute statistics")
    assert lab.pi_signed_in.call_count == 2


def test_pi_click_does_not_switch_sandbox_or_override_explicit_harness(lab, monkeypatch, tmp_path):
    monkeypatch.setenv("NVFLARE_PI_SANDBOX", "course")
    workspace = tmp_path / "shared"
    workspace.mkdir()
    original = pi_sandbox("course", workspace)
    monkeypatch.setattr(lab, "show_agent_buttons", Mock())
    monkeypatch.setattr(lab, "available_harnesses", Mock(return_value=(pi_sandbox("other", workspace),)))
    monkeypatch.setattr(lab, "pi_signed_in", Mock())
    monkeypatch.setattr(lab, "run_exercise", Mock(return_value=None))
    lab.analyze_images("Inspect images")
    monkeypatch.setenv("NVFLARE_PI_SANDBOX", "other")
    lab.show_agent_buttons.call_args.args[0](original)
    lab.run_exercise.assert_not_called()
    lab.analyze_images("Inspect images", harnesses=[original])
    lab.show_agent_buttons.call_args.args[0](original)
    lab.run_exercise.assert_called_once_with("image", original, "Inspect images")
    lab.pi_signed_in.assert_not_called()


def test_lesson_accepts_an_external_harness_and_its_skill_directory(lab, monkeypatch):
    monkeypatch.setattr(lab, "_show_results", Mock(return_value=True))
    panel = Mock()
    invoke = Mock()
    monkeypatch.setattr(lab, "show_agent_buttons", panel)
    monkeypatch.setattr(lab, "run_with_activity", invoke)
    demo = AgentHarness("demo", ("demo-cli",), Mock(), skills_dir=".demo/skills")
    lab.convert_pytorch("Use my script", harnesses=[demo])
    callback, choices = panel.call_args.args
    assert choices == [demo]
    invoke.assert_not_called()
    callback(demo)
    project = invoke.call_args.kwargs["project_dir"]
    assert (project / ".demo/skills/nvflare-convert-pytorch/SKILL.md").is_file()
    assert not (project / ".agents").exists()
    invoke.assert_called_once_with(
        "Use my script", harness=demo, project_dir=project, simulator_workspace=project / "workspace", credentials=ANY
    )


def test_history_starts_with_the_first_successful_local_comparison(lab, monkeypatch, capsys):
    import compare_runs as compare

    widgets = Mock()
    widgets.Button.side_effect = lambda **kwargs: Mock(disabled=False, **kwargs)
    widgets.Label.side_effect = widgets.HTML.side_effect = Mock
    widgets.HBox.side_effect = lambda children=(), **kwargs: Mock(children=children)
    monkeypatch.setitem(lab.sys.modules, "ipywidgets", widgets)
    monkeypatch.setitem(lab.sys.modules, "IPython.display", Mock())
    record = Mock(wraps=lab._record_run)
    monkeypatch.setattr(lab, "_record_run", record)

    def write_metrics(workspace, accuracy):
        path = workspace / "job/server/simulate_job/metrics/round_metrics.jsonl"
        path.parent.mkdir(parents=True)
        row = {
            "round": 0,
            "sites": [{"name": "site-1"}],
            "aggregated_metrics": [{"name": "accuracy", "value": accuracy}],
        }
        path.write_text(json.dumps(row))

    def generate(prompt, *, project_dir, simulator_workspace, **kwargs):
        for name in ("client.py", "job.py"):
            (project_dir / "source" / name).touch()
        write_metrics(simulator_workspace, 70)
        return "Simulation exited 1 after the first round."

    def run(folder, args, workspace, env):
        write_metrics(workspace, 20 if workspace.name == "generated" else 30)

    monkeypatch.setattr(lab, "run_with_activity", generate)
    monkeypatch.setattr(compare, "_run", Mock(side_effect=RuntimeError("failed")))
    lab.run_exercise("pytorch", CODEX, "Three rounds")
    assert "Unverified" in capsys.readouterr().out
    controls, results, _ = widgets.VBox.call_args.args[0]

    def click():
        button = controls.children[0]
        button.on_click.call_args.args[0](button)

    record.assert_not_called()
    click()
    record.assert_not_called()
    monkeypatch.setattr(compare, "_run", run)
    click()
    assert "Agent run (unverified)" in results.value
    assert lab._previous_runs["pytorch"][2]["Round 1 · accuracy"] == 20
    click()
    record.assert_called_once()
    comparison = lab._record_run("pytorch", "claude", "One round <test>", {"accuracy": 40})
    assert "Three rounds" in comparison and "One round &lt;test&gt;" in comparison
    assert "Previous · codex" in comparison and "Current · claude" in comparison


def test_tabular_input_omits_comment_before_schema_inspection(tmp_path, monkeypatch):
    downloader = load_module("download_data")
    files = [Mock(), Mock()]
    files[0].iter_lines.return_value = [b"38, Private", b""]
    files[1].iter_lines.return_value = [b"|1x3 Cross validator", b"42, Private"]
    monkeypatch.setattr(downloader.requests, "get", Mock(side_effect=files))
    downloader.prepare_data(tmp_path)
    assert (tmp_path / "site-1/data.csv").read_text() == "38, Private\n"
    assert (tmp_path / "site-2/data.csv").read_text() == "42, Private\n"


def test_statistics_distinguish_counts_from_withheld_histograms(lab, capsys):
    counts = {f"site-{i}": {"data": 128} for i in range(1, 5)}
    stats = {"intensity": {"count": counts}}
    lab._summarize_statistics(stats, "image")
    assert "Missing reference counts" in capsys.readouterr().out
    counts["Global"] = {"data": 512}
    stats["intensity"]["failure_count"] = {"Global": {"data": 1}}
    lab._summarize_statistics(stats, "image")
    output = capsys.readouterr().out
    assert "512" in output and "privacy filter" in output
    assert "Load failures: 1" in output and "Readable images: 511" in output


@pytest.mark.parametrize(
    "exercise,reference",
    [
        (
            "pytorch",
            COURSE
            / "chapter-1_running_federated_learning_applications/01.2_convert_deep_learning_to_federated_learning/code",
        ),
        ("lightning", APPLICATIONS / "02.2_convert_torch_lightning_to_federated_learning/code"),
        ("tabular", APPLICATIONS / "02.1_federated_statistics/federated_statistics_with_tabular_data/code"),
        ("image", APPLICATIONS / "02.1_federated_statistics/federated_statistics_with_image_data/code"),
    ],
)
def test_comparison_uses_the_original_course_code(exercise, reference):
    compare = load_module("compare_runs")
    manual = compare.REFERENCE / exercise
    original = {"pytorch": "client_evaluate.py", "image": "stats.py", "tabular": "stats.py"}.get(exercise, "client.py")
    assert (manual / "client.py").read_bytes() == (reference / original).read_bytes()
    if exercise != "pytorch":
        expected = (reference / "job.py").read_text().replace("from stats import ", "from client import ")
        assert (manual / "job.py").read_text() == expected
    html = compare.comparison_html(exercise, "client.py", "<script>malicious()</script>")
    assert "<script>" not in html and "&lt;script&gt;" in html


def test_pytorch_reference_exports_client_with_final_evaluation_by_default(tmp_path, monkeypatch):
    pytest.importorskip("torch")
    compare = load_module("compare_runs")
    folder = tmp_path / "reference"
    assert compare._reference_command("pytorch", None, folder) == []
    monkeypatch.chdir(folder)
    monkeypatch.syspath_prepend(str(folder))
    spec = importlib.util.spec_from_file_location("model", folder / "model.py")
    model = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, "model", model)
    spec.loader.exec_module(model)
    job = load_module("reference/pytorch/job")
    job.create_recipe().export(str(tmp_path / "exported"))
    server = json.loads(next((tmp_path / "exported").rglob("config_fed_server.json")).read_text())
    assert server["workflows"][-1]["path"].endswith(".CrossSiteModelEval")
    path = next((tmp_path / "exported").rglob("config_fed_client.json"))
    client = json.loads(path.read_text())
    assert client["executors"][0]["executor"]["args"]["task_script_path"] == "client.py"
    assert (path.parent.parent / "custom/client.py").read_bytes() == (folder / "client.py").read_bytes()


def test_auxiliary_metrics_keep_preview_and_comparison_available(lab, tmp_path, monkeypatch):
    import compare_runs as compare

    monkeypatch.setitem(lab.sys.modules, "IPython.display", Mock())
    monkeypatch.setattr(lab, "panel_display", Mock())
    monkeypatch.setattr(lab, "compare_button", Mock())
    (tmp_path / "source").mkdir()
    for name in ("client.py", "job.py"):
        (tmp_path / "source" / name).touch()
    path = tmp_path / "workspace/job/server/simulate_job/metrics/round_metrics.jsonl"
    path.parent.mkdir(parents=True)
    row = {
        "round": 0,
        "aggregated_metrics": [{"name": "accuracy", "value": 70.0}, {"name": "ready", "value": True}],
        "sites": [
            {
                "name": "site-1",
                "metrics": [{"name": "accuracy", "value": 80.0}, {"name": "passed", "value": True}],
            },
            {
                "name": "site-2",
                "metrics": [{"name": "accuracy", "value": 60.0}, {"name": "split", "value": "validation"}],
            },
        ],
    }
    path.write_text(json.dumps(row))
    assert lab._show_results(tmp_path, "pytorch", {})
    lab.compare_button.assert_called_once()
    metrics = compare.measure_run("pytorch", tmp_path / "workspace")
    assert metrics["Round 1 · accuracy"] == 70.0
    assert metrics["Round 1 · site-1 · accuracy"] == 80.0
    assert metrics["Round 1 · site-2 · accuracy"] == 60.0
    assert "validation" not in str(metrics)


@pytest.mark.parametrize("exercise,metric", [("pytorch", "accuracy"), ("lightning", "val_acc")])
def test_equal_aggregate_does_not_hide_swapped_site_scores(lab, tmp_path, capsys, exercise, metric):
    import compare_runs as compare

    def measure(first, second):
        row = {
            "round": 0,
            "aggregated_metrics": [{"name": metric, "value": 0.7}],
            "sites": [
                {"name": "site-2", "weight": 7, "metrics": [{"name": metric, "value": second}]},
                {"name": "site-1", "weight": 7, "metrics": [{"name": metric, "value": first}]},
            ],
        }
        path.write_text(json.dumps(row))
        return compare.measure_run(exercise, tmp_path)

    path = tmp_path / "job/server/simulate_job/metrics/round_metrics.jsonl"
    path.parent.mkdir(parents=True)
    generated = measure(0.8, 0.6)
    lab._show_rounds(compare.parse_rounds(exercise, path.read_text()), exercise)
    assert f"site-1 · {metric}=0.8, site-2 · {metric}=0.6" in capsys.readouterr().out
    manual = measure(0.6, 0.8)
    assert generated[f"Round 1 · {metric}"] == manual[f"Round 1 · {metric}"] == 0.7
    for site, scores in (("site-1", (0.8, 0.6)), ("site-2", (0.6, 0.8))):
        key = f"Round 1 · {site} · {metric}"
        assert (generated[key], manual[key]) == scores


def test_huggingface_comparison_keeps_site_metrics_and_omits_timings(lab, tmp_path, capsys):
    file = tmp_path / "job/server/simulate_job/metrics/round_metrics.jsonl"
    file.parent.mkdir(parents=True)
    row = {
        "round": 0,
        "aggregated_metrics": [
            {"name": "eval_accuracy", "value": 0.5},
            {"name": "eval_loss", "value": 0.7},
            {"name": "eval_runtime", "value": 0.13},
        ],
        "sites": [
            {"name": "site-2", "metrics": [{"name": "eval_accuracy", "value": 1.0}]},
            {
                "name": "site-1",
                "metrics": [{"name": "eval_accuracy", "value": 0.0}, {"name": "eval_loss", "value": 0.8}],
            },
        ],
    }
    file.write_text(json.dumps(row))
    import compare_runs as compare

    lab._show_rounds(compare.parse_rounds("huggingface", file.read_text()), "huggingface")
    output = capsys.readouterr().out
    metrics = compare.measure_run("huggingface", tmp_path)
    assert metrics["Round 1 · eval_accuracy"] == 0.5
    assert metrics["Round 1 · site-1 · eval_loss"] == 0.8
    assert metrics["Round 1 · site-2 · eval_loss"] == "missing"
    assert "site-2 · eval_accuracy=1.0" in output
    assert "eval_runtime" not in output and "eval_runtime" not in str(metrics)


def test_reference_image_histogram_counts_each_rgb_and_grayscale_pixel_once():
    from PIL import Image

    # Exercise the actual conversion and histogram without requiring MONAI in the unit suite.
    data = Mock()
    with patch.dict("sys.modules", {"monai.data": data, "monai.transforms": Mock()}):
        stats = load_module("reference/image/client").ImageStatistics()
    images = {"gray": Image.new("L", (2, 2), 200), "rgb": Image.new("RGB", (2, 2), (255, 0, 0))}
    stats.data_list = {"train": [{"image": name} for name in images]}
    with patch.object(stats, "_load_data_list"):
        stats.initialize(Mock())
    stats.loader.register.assert_called_once_with(data.PILReader.return_value)
    convert = data.PILReader.call_args.kwargs["converter"]
    stats.loader.side_effect = lambda name: convert(images[name])
    histogram = stats.histogram("train", "intensity", 4, 0, 256)
    # Red has grayscale intensity 76. Counting channels would produce 12 samples for the RGB image.
    assert [b.sample_count for b in histogram.bins] == [0, 4, 0, 4]
    assert stats.failure_count("train", "intensity") == 0
    for error in (OSError(), EOFError(), Image.DecompressionBombError()):
        stats.loader.side_effect = [images["gray"], error]
        histogram = stats.histogram("train", "intensity", 4, 0, 256)
        assert stats.count("train", "intensity") == 2
        assert sum(b.sample_count for b in histogram.bins) == 4
        assert stats.failure_count("train", "intensity") == 1
    stats.loader.side_effect = TypeError("loader bug")
    with pytest.raises(TypeError, match="loader bug"):
        stats.histogram("train", "intensity", 4, 0, 256)


@pytest.mark.parametrize(
    "file", ["source/client.py", "source/job.py", "workspace/job/server/simulate_job/metrics/round_metrics.jsonl"]
)
def test_generated_files_with_callback_credentials_stay_out_of_preview_and_history(lab, monkeypatch, capsys, file):
    display = Mock()
    monkeypatch.setitem(lab.sys.modules, "IPython.display", Mock(display=display, HTML=str))
    monkeypatch.setattr(lab, "compare_button", Mock())
    monkeypatch.setattr(lab, "show_agent_buttons", Mock())
    provider = Mock(return_value={"CODEX_API_KEY": "private-run-token"})
    agent = replace(CODEX, credential_provider=provider)

    def generate(prompt, *, project_dir, credentials, **kwargs):
        for name in ("client.py", "job.py"):
            (project_dir / "source" / name).write_text("pass")
        path = project_dir / file
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(credentials["CODEX_API_KEY"])

    monkeypatch.setattr(lab, "run_with_activity", generate)
    lab.convert_pytorch("Convert this", harnesses=[agent])
    lab.show_agent_buttons.call_args.args[0](agent)
    provider.assert_called_once_with("codex")
    output = capsys.readouterr().out
    assert "Comparison disabled" in output and "private-run-token" not in output
    assert "private-run-token" not in str(display.call_args_list)
    lab.compare_button.assert_not_called()
    assert not lab._previous_runs


def test_installer_uses_only_enabled_targets_and_checks_shared_files(lab, monkeypatch, tmp_path):
    project = tmp_path / "shared"
    project.mkdir()
    pi = pi_sandbox("course", project)
    discover = Mock(return_value=(pi, DEVIN))
    run = Mock(return_value=Mock(returncode=0, stdout="success"))
    monkeypatch.setattr(lab, "available_harnesses", discover)
    monkeypatch.setattr(lab.subprocess, "run", run)
    with pytest.raises(RuntimeError, match="Could not verify"):
        lab._install_project_skills(str(project))
    assert run.call_args_list[0].args[0][6:] == ["-a", "pi", "-a", "devin", "-y"]
    run.reset_mock()
    discover.return_value = ()
    with pytest.raises(ValueError, match="No enabled"):
        lab._install_project_skills(str(project))
    run.assert_not_called()


@pytest.mark.parametrize("row", ["{}", '{"round":0,"sites":null}', "not JSON"])
def test_malformed_metrics_report_a_completed_agent_run(lab, monkeypatch, capsys, row):
    monkeypatch.setitem(lab.sys.modules, "IPython.display", Mock())
    monkeypatch.setattr(lab, "compare_button", Mock())

    def generate(prompt, *, project_dir, **kwargs):
        for name in ("client.py", "job.py"):
            (project_dir / "source" / name).write_text("pass")
        report = project_dir / "workspace/job/server/simulate_job/metrics/round_metrics.jsonl"
        report.parent.mkdir(parents=True)
        report.write_text(row)

    monkeypatch.setattr(lab, "run_with_activity", generate)
    assert lab.run_exercise("pytorch", CODEX, "Convert") is None
    output = capsys.readouterr().out
    assert "The agent finished" in output and "round_metrics.jsonl" in output
    assert "Could not run the agent" not in output
    lab.compare_button.assert_not_called()


def _stub_exercise_downloads(lab, monkeypatch, tmp_path, exercise):
    monkeypatch.setattr(lab, "_check_dependencies", Mock())
    if exercise == "tabular":

        def download(command, **kwargs):
            assert command[1:3] == [str(CODE / "download_data.py"), "--data_root_dir"]
            for site in ("site-1", "site-2"):
                folder = Path(command[3]) / site
                folder.mkdir(parents=True)
                (folder / "data.csv").touch()

        monkeypatch.setattr(lab.subprocess, "run", download)
    elif exercise == "image":
        dataset = tmp_path / "dataset"
        for category in ("COVID", "Lung_Opacity", "Normal", "Viral Pneumonia"):
            folder = dataset / category / "images"
            folder.mkdir(parents=True)
            (folder / "input.png").touch()
        monkeypatch.setitem(lab.sys.modules, "kagglehub", Mock(dataset_download=Mock(return_value=dataset)))


@pytest.mark.parametrize("exercise", ["image", "tabular"])
def test_reference_uses_inputs_captured_before_agent_edits(lab, monkeypatch, tmp_path, exercise):
    import compare_runs as compare

    _stub_exercise_downloads(lab, monkeypatch, tmp_path, exercise)
    project = tmp_path / "project"
    project.mkdir()
    inputs = lab._prepare(exercise, project)
    filename = "input.png" if exercise == "image" else "data.csv"
    generated = project / "data/site-1" / filename
    generated.write_bytes(b"changed during generation")
    reference = tmp_path / "manual"
    compare._reference_command(exercise, inputs, reference)
    generated.write_bytes(b"changed during local comparison")
    if exercise == "image":
        manifest = json.loads((reference / "data/site-1.json").read_text())
        original = Path(manifest["data"][0]["image"])
        assert original == tmp_path / "dataset/COVID/images/input.png"
    else:
        original = reference / "data/site-1/data.csv"
    assert original.read_bytes() == b""


@pytest.mark.parametrize("name", ["codex", "claude", "devin", "pi"])
@pytest.mark.parametrize(
    "exercise,skill",
    [
        ("pytorch", "nvflare-convert-pytorch"),
        ("lightning", "nvflare-convert-lightning"),
        ("huggingface", "nvflare-convert-huggingface"),
        ("tabular", "nvflare-fed-stats"),
        ("image", "nvflare-fed-stats"),
    ],
)
def test_notebook_agent_matrix(lab, monkeypatch, tmp_path, capsys, name, exercise, skill):
    """Each default prompt must reach the selected agent and offer a local comparison after file generation."""
    _stub_exercise_downloads(lab, monkeypatch, tmp_path, exercise)
    shared = tmp_path / "shared"
    shared.mkdir()
    harness = {"codex": CODEX, "claude": CLAUDE, "devin": DEVIN, "pi": pi_sandbox("course", shared)}[name]
    monkeypatch.setenv("NVFLARE_PI_SANDBOX", "course")
    monkeypatch.setattr(lab, "available_harnesses", Mock(return_value=(harness,)))
    monkeypatch.setattr(lab, "pi_signed_in", Mock(return_value=True))
    monkeypatch.setattr(lab, "resolve_credentials", Mock(return_value={}))
    monkeypatch.setitem(lab.sys.modules, "IPython.display", Mock(HTML=str))
    for attr in ("show_agent_buttons", "panel_display", "compare_button"):
        monkeypatch.setattr(lab, attr, Mock())

    def generate(prompt, *, project_dir, harness, simulator_workspace, credentials):
        assert simulator_workspace == project_dir / "workspace"
        assert credentials == {}
        skills = ".claude/skills" if name == "claude" else ".agents/skills"
        assert (project_dir / skills / skill / "SKILL.md").is_file()
        if exercise in ("tabular", "image"):
            pattern = "site-*/data.csv" if exercise == "tabular" else "site-*/input.png"
            assert len(list((project_dir / "data").glob(pattern))) == (2 if exercise == "tabular" else 4)
            folder = project_dir
        else:
            folder = project_dir / "source"
            assert (folder / "train.py").is_file()
        for output in ("client.py", "job.py"):
            assert not (folder / output).exists()
            (folder / output).write_text(f"# generated {output}")

    invoke = Mock(side_effect=generate)
    monkeypatch.setattr(lab, "run_with_activity", invoke)
    cells = json.loads((CODE.parent / "agent_skills.ipynb").read_text())["cells"]
    cell = next(cell for cell in cells if cell["id"] == exercise)
    exec("".join(cell["source"]), vars(lab))
    invoke.assert_not_called()
    lab.show_agent_buttons.call_args.args[0](harness)
    invoke.assert_called_once()
    assert invoke.call_args.args == (lab.prompt,)
    assert invoke.call_args.kwargs["harness"] is harness
    project = invoke.call_args.kwargs["project_dir"]
    assert project.parent == {"pi": shared.resolve(), "devin": tmp_path / "nvflare-devin"}.get(name, tmp_path)
    previews = [call.args[0] for call in lab.panel_display.call_args_list]
    assert len(previews) == 2
    for filename, preview in zip(("client.py", "job.py"), previews):
        assert f"# generated {filename}" in preview
        assert f"Generated · {filename}" in preview and f"Hand-written · {filename}" in preview
    assert "Run and compare" in capsys.readouterr().out
    lab.compare_button.assert_called_once_with(project, exercise, on_first_run=ANY, credentials={}, inputs=ANY)
    assert not lab._previous_runs
    record = lab.compare_button.call_args.kwargs["on_first_run"]
    assert not record({"value": 1})
    assert lab._previous_runs[exercise] == (name, lab.prompt, {"value": 1})
    lab.subprocess.Popen.assert_not_called()


def test_comparison_button_checks_original_callback_key_on_every_retry(lab, monkeypatch, tmp_path):
    import compare_runs as compare

    secret = "one-time-callback-secret"
    provider = Mock(return_value={"CUSTOM_TOKEN": secret})
    harness = replace(CODEX, credential_provider=provider)
    widgets = Mock()
    widgets.Button.side_effect = lambda **kwargs: Mock(disabled=False, **kwargs)
    widgets.Label.side_effect = widgets.HTML.side_effect = Mock
    widgets.HBox.side_effect = lambda children=(), **kwargs: Mock(children=children)
    monkeypatch.setitem(lab.sys.modules, "ipywidgets", widgets)
    monkeypatch.setitem(lab.sys.modules, "IPython.display", Mock())

    def generate(prompt, *, project_dir, **kwargs):
        for name in ("client.py", "job.py"):
            (project_dir / "source" / name).write_text("pass")

    def run(folder, args, workspace, env):
        assert "CUSTOM_TOKEN" not in env
        output = workspace / "job/server/simulate_job/metrics/round_metrics.jsonl"
        output.parent.mkdir(parents=True)
        value = secret if workspace.name == "generated" else 0.5
        output.write_text(
            json.dumps({"round": 0, "sites": [], "aggregated_metrics": [{"name": "acc", "value": value}]})
        )

    monkeypatch.setattr(lab, "run_with_activity", generate)
    monkeypatch.setattr(compare, "_run", run)
    lab.run_exercise("pytorch", harness, "Convert my code")
    controls, results, logs = widgets.VBox.call_args.args[0]
    for _ in range(2):
        button = controls.children[0]
        button.on_click.call_args.args[0](button)
        assert "credential" in results.value and secret not in results.value
        assert "pytorch" not in lab._previous_runs
    provider.assert_called_once_with("codex")
    assert not lab._record_run("pytorch", "codex", "Next prompt", {"accuracy": 0.5})
