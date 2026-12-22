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

"""Compare a learner's generated files and simulator results with the hand-written lesson."""

import json
import math
import shutil
import subprocess
import sys
import tempfile
from html import escape
from pathlib import Path

from nvflare.tool.agent.coding_agent_auth import redact, subprocess_env
from nvflare.tool.agent.coding_agent_runner import managed_process
from nvflare.tool.notebook.agent_activity import panel_display, panel_print
from nvflare.tool.notebook.progress import Progress

CODE = Path(__file__).resolve().parent
REFERENCE = CODE / "reference"
JOB_TIMEOUT = 15 * 60
CLIENTS = {
    "pytorch": "client_evaluate.py",
    "lightning": "client.py",
    "huggingface": "client.py",
    "tabular": "stats.py",
    "image": "stats.py",
}
RESULTS = {"tabular": "adults_stats.json", "image": "image_stats.json"}
SITE_METRICS = {
    "pytorch": ("accuracy",),
    "lightning": ("val_acc",),
    "huggingface": ("eval_loss", "eval_accuracy"),
}
GUIDES = {
    "pytorch": "Follow the received weights through evaluation, training and send. Where does each client report its optimizer steps?",
    "lightning": "Look for the trainer patch and compare the order of validation and training.",
    "huggingface": (
        "Find nvflare.client.hf and flare.patch(trainer). How does each client select its local sentences? "
        "Check that trainer.evaluate() runs before trainer.train() in each round."
    ),
    "tabular": "Compare the two site loaders and the train/test split. The notebook already removed the test file comment.",
    "image": "Compare how each client finds images, counts files and computes pixel intensity histograms.",
}


def comparison_html(exercise, filename, generated):
    """Show source as escaped text. Never import generated code into the notebook."""
    client = filename == "client.py"
    name = CLIENTS[exercise] if client else "job.py"
    manual = (REFERENCE / exercise / name).read_text(encoding="utf-8")
    title = "Compare the clients" if client else "Compare the jobs"
    guide = GUIDES[exercise] if client else "Compare the recipe, sites and simulation settings."

    def column(label, text):
        # Align the client entry points even when the hand-written file also defines training helpers.
        pre = (
            "<pre style='max-height:24em;overflow:auto;white-space:pre;font-size:12px;padding:8px;"
            "border:1px solid var(--jp-border-color2)'>"
        )
        start = text.find("\ndef main(") if client and exercise not in RESULTS else -1
        before = ""
        if start > 0:
            before = f"<details><summary>Imports and helpers</summary>{pre}{escape(text[:start])}</pre></details>"
            text = text[start + 1 :]
        return (
            "<div style='flex:1 1 350px;min-width:0'>" f"<b>{escape(label)}</b>{before}{pre}{escape(text)}</pre></div>"
        )

    return (
        f"<details {'open' if client else ''}><summary><b>{title}</b></summary><p>{guide}</p>"
        "<div style='display:flex;flex-wrap:wrap;gap:12px'>"
        + column(f"Generated · {filename}", generated)
        + column(f"Hand-written · {name}", manual)
        + "</div></details>"
    )


def _reference_command(exercise, inputs, folder):
    # Only the hand-written run receives the reference files. Keep them out of the agent's project.
    shutil.copytree(REFERENCE / exercise, folder, ignore=shutil.ignore_patterns("__pycache__", "outputs", "fl_job"))
    if exercise == "huggingface":
        return []
    if exercise in ("pytorch", "lightning"):
        shutil.copyfile(CODE / exercise / "model.py", folder / "model.py")
        if exercise == "pytorch":
            shutil.copyfile(CODE / exercise / "prepare_data.py", folder / "prepare_data.py")
            return ["--client-script", "client_evaluate.py"]
        return []

    # These inputs were captured before the agent could modify its copy.
    data = folder / "data"
    if not inputs:
        raise ValueError("Missing original statistics inputs. Prepare the exercise again.")
    for site, content in inputs.items():
        if exercise == "tabular":
            (data / site).mkdir(parents=True)
            # The original loader skips the UCI comment at site-2.
            header = b"|1x3 Cross validator\n" if site == "site-2" else b""
            (data / site / "data.csv").write_bytes(header + content)
        else:
            data.mkdir(exist_ok=True)
            (data / f"{site}.json").write_bytes(content)
    return ["--data_root_dir", str(data)]


def _run(folder, args, workspace, env):
    log = workspace.with_suffix(".log")
    command = [sys.executable, "-u", "job.py", *args]
    with (
        log.open("w+b") as stream,
        managed_process(
            command,
            cwd=folder,
            env=dict(env, NVFLARE_SIMULATOR_WORKSPACE_ROOT=str(workspace)),
            stdin=subprocess.DEVNULL,
            stdout=stream,
            stderr=subprocess.STDOUT,
        ) as process,
    ):
        try:
            status = process.wait(timeout=JOB_TIMEOUT)
        except subprocess.TimeoutExpired:
            raise TimeoutError(
                f"{workspace.name} job timed out after {JOB_TIMEOUT // 60} minutes. Check {log}."
            ) from None
        if status:
            # Generated jobs can print secrets. Recognize known errors without
            # copying arbitrary log text into the notebook.
            stream.seek(max(0, stream.tell() - 4096))
            tail = stream.read(4096).rstrip()
            message = f"{workspace.name.capitalize()} job exited with status {status}."
            if tail.endswith(b"FedAvgRecipe.__init__() missing 1 required keyword-only argument: 'min_clients'"):
                message += (
                    f" FedAvgRecipe is missing min_clients in {folder / 'job.py'}. "
                    "Set it to the minimum sites required per round. For both sites in this exercise, "
                    "use min_clients=2. SimEnv only sets the total number of sites. Then click Try again."
                )
            elif tail.endswith(
                (
                    b"TypeError: FedStatsRecipe.__init__() got an unexpected keyword argument 'min_noise'",
                    b"TypeError: FedStatsRecipe.__init__() got an unexpected keyword argument 'max_noise'",
                )
            ):
                message += (
                    f" FedStatsRecipe does not accept min_noise or max_noise. In {folder / 'job.py'}, "
                    "remove those arguments to use the default privacy filters. Check that the job resolves "
                    "the data folder to an absolute path before launching the simulator. Then click Try again."
                )
            raise RuntimeError(f"{message} Check {log}.")


def round_metrics(exercise, row):
    """Show the same measurements after an agent run and in the comparison table."""
    values = {m["name"]: m["value"] for m in row["aggregated_metrics"]}
    names = SITE_METRICS[exercise]
    if exercise == "huggingface":
        # Trainer also reports machine-dependent timings. Keep the focus on validation.
        values = {name: values.get(name, "missing") for name in names}
    for site in sorted(row["sites"], key=lambda s: s["name"]):
        metrics = {m["name"]: m["value"] for m in site.get("metrics", [])}
        for name in names:
            values[f"{site['name']} · {name}"] = metrics.get(name, "missing")
    return values


def image_counts(values):
    """Only derive a readable count when every reported split has a failure count."""
    counts = values.get("count", {}).get("Global", {})
    failures = values.get("failure_count", {}).get("Global", {})
    discovered = sum(counts.values()) if counts else "unavailable"
    failed = readable = "unavailable"
    if counts and counts.keys() == failures.keys() and all(0 <= failures[k] <= counts[k] for k in counts):
        failed = sum(failures.values())
        readable = discovered - failed
    return {"Discovered images": discovered, "Load failures": failed, "Readable images": readable}


class CredentialInResult(ValueError):
    """A result containing a known credential must never reach the notebook or history."""


def check_credentials(text, credentials):
    if redact(text, credentials) != text:
        raise CredentialInResult(
            "A generated file contains a credential. Comparison disabled. Review the project privately and rotate the key."
        )


def checked_json(text, credentials):
    """Check the serialized result and any strings decoded from JSON escapes."""
    check_credentials(text, credentials)
    data = json.loads(text)
    if "\\" in text:
        pending = [data]
        while pending:
            value = pending.pop()
            if isinstance(value, dict):
                pending.extend(value.keys())
                pending.extend(value.values())
            elif isinstance(value, list):
                pending.extend(value)
            elif isinstance(value, str):
                check_credentials(value, credentials)
    return data


def read_output(path, root, credentials):
    """Use the same boundaries for generated code and simulator artifacts."""
    check_credentials(str(path), credentials)
    if root.is_symlink() or not path.resolve().is_relative_to(root.resolve()) or not path.is_file():
        raise ValueError("Unexpected output path. Review the project privately.")
    if path.stat().st_size > 2_000_000:
        raise ValueError(f"File too large for the notebook. Inspect {path.relative_to(root)} locally.")
    text = path.read_text(encoding="utf-8")
    check_credentials(text, credentials)
    return text


def _number(value):
    return type(value) in (int, float) and math.isfinite(value)


def _validate_metrics(metrics, numeric_names, *, site=False):
    """Match MetricsArtifactWriter's scalar types while keeping lesson scores numeric."""
    if not isinstance(metrics, list):
        raise ValueError("Invalid metric list.")
    for metric in metrics:
        name, value = metric["name"], metric["value"]
        if not isinstance(name, str) or not name.strip():
            raise ValueError("Invalid metric name.")
        if _number(value):
            continue
        # The writer accepts Boolean flags at both levels, and text only at sites.
        if name in numeric_names or not (isinstance(value, bool) or (site and isinstance(value, str))):
            raise ValueError("Invalid measurement.")


def parse_rounds(exercise, content, credentials=None):
    numeric_names = SITE_METRICS[exercise]
    if exercise == "lightning":
        numeric_names += ("val_loss",)  # Compared in the aggregate alongside val_acc.
    rows = [checked_json(line, credentials) for line in content.splitlines() if line.strip()]
    if not rows:
        raise ValueError("Missing round metrics.")
    for number, row in enumerate(rows):
        if type(row["round"]) is not int or row["round"] != number:
            raise ValueError("Missing round metrics or duplicate round IDs.")
        sites = row["sites"]
        if not isinstance(sites, list) or not sites:
            raise ValueError("Missing sites.")
        names = [site["name"] for site in sites]
        if len(set(names)) != len(names) or not all(isinstance(n, str) and n.strip() for n in names):
            raise ValueError("Missing or duplicate sites.")
        metrics = row["aggregated_metrics"]
        _validate_metrics(metrics, numeric_names)
        if not any(_number(metric["value"]) for metric in metrics):
            raise ValueError("Missing measurements.")
        for site in sites:
            _validate_metrics(site.get("metrics", []), numeric_names, site=True)
    return rows


def _statistics(content, exercise, credentials):
    stats = checked_json(content, credentials)
    if not isinstance(stats, dict) or not stats:
        raise ValueError("Missing statistics.")
    feature = "Age" if exercise == "tabular" else next(iter(stats))
    values = stats[feature]
    # Privacy filters can suppress individual sites, splits or entire histograms.
    measured = False
    for key in ("count", "failure_count", "mean", "stddev", "histogram"):
        for splits in values.get(key, {}).values():
            for value in splits.values():
                if key == "histogram":
                    if not isinstance(value, list):
                        raise ValueError("Invalid histogram.")
                    for low, high, count in value:
                        if not all(map(_number, (low, high, count))) or low >= high or count < 0:
                            raise ValueError("Invalid histogram.")
                        measured = True
                elif not _number(value):
                    raise ValueError("Invalid statistic.")
                else:
                    measured = True
    if not measured:
        raise ValueError("Missing measurements.")
    return stats


def read_result(exercise, workspace, credentials=None, *, optional=False):
    """Validate one report before displaying or retaining any of its measurements."""
    result = RESULTS.get(exercise, "round_metrics.jsonl")
    paths = list(workspace.glob(f"*/server/simulate_job/*/{result}"))
    if optional and not paths:
        return None
    if len(paths) != 1:
        raise ValueError(f"Expected one {result} under {workspace.name}. Found {len(paths)}.")
    path = paths[0]
    try:
        content = read_output(path, workspace, credentials)
        if exercise in RESULTS:
            data = _statistics(content, exercise, credentials)
        else:
            data = parse_rounds(exercise, content, credentials)
    except CredentialInResult:
        raise
    except (OSError, ValueError, KeyError, TypeError, AttributeError, OverflowError, RecursionError):
        label = path.relative_to(workspace)
        raise ValueError(f"Invalid or incomplete results in {label}. Check the simulation report.") from None
    return path, data


def measure_run(exercise, workspace, env=None, *, credentials=None):
    path, data = read_result(exercise, workspace, credentials)
    if exercise in RESULTS:
        feature = "Age" if exercise == "tabular" else next(iter(data))
        values = data[feature]
        if exercise == "tabular":
            counts = {
                f"Age · {stat} · {split}": values.get(stat, {}).get("Global", {}).get(split, "withheld")
                for stat in ("count", "mean", "stddev")
                for split in ("train", "test")
            }
            histograms = values.get("histogram", {}).get("Global", {})
            for split in ("train", "test"):
                counts[f"Age · histogram bins · {split}"] = len(histograms.get(split, [])) or "withheld"
            return counts
        bins = values.get("histogram", {}).get("Global", {})
        return {
            **image_counts(values),
            "Bins": sum(map(len, bins.values())) or "withheld",
            "Intensity histogram": next(iter(bins.values())) if len(bins) == 1 else None,
            "Pixels": sum(b[2] for histogram in bins.values() for b in histogram) if bins else "withheld",
        }

    summary = {}
    for row in data:
        number = row["round"] + 1
        for name, value in round_metrics(exercise, row).items():
            summary[f"Round {number} · {name}"] = value
        summary[f"Round {number} · weights"] = ", ".join(
            f"{s['name']}={s.get('weight', '?')}" for s in sorted(row["sites"], key=lambda s: s["name"])
        )
    if exercise == "pytorch":
        checkpoint = path.parent.parent / "app_server/FL_global_model.pt"
        if checkpoint.is_file() and checkpoint.resolve().is_relative_to(workspace.resolve()):
            output = subprocess.check_output(
                [sys.executable, "score.py", str(checkpoint)],
                cwd=CODE / "pytorch",
                env=env or subprocess_env(),
                text=True,
                timeout=JOB_TIMEOUT,
            )
            for site, accuracy in checked_json(output, credentials).items():
                summary[f"Final accuracy · {site}"] = f"{accuracy:.2f}%"
    return summary


def _histogram_difference(bins, baseline):
    if not bins or not baseline:
        return "Histogram withheld or unavailable"
    if len(bins) != len(baseline):
        return "Different bin counts"
    if any(a[:2] != b[:2] for a, b in zip(bins, baseline)):
        return "Different bin edges"
    difference = max(abs(a[2] - b[2]) for a, b in zip(bins, baseline))
    return f"Same bin edges · largest count difference {difference}"


def results_table(results):
    measures = dict.fromkeys(key for values in results.values() for key in values)
    headings = "".join(f"<th>{escape(name)}</th>" for name in results)
    rows = []
    # A later prompt may ask for additional rounds. Keep the final evaluation at the bottom.
    for metric in sorted(measures, key=lambda name: name.startswith("Final accuracy")):
        values = [col.get(metric) for col in results.values()]
        if metric == "Intensity histogram":
            # Compare against the manual job, or against the previous prompt in history.
            baseline = -1 if "Hand-written" in results else 0
            reference = values[baseline]
            values = [_histogram_difference(bins, reference) for bins in values]
            values[baseline] = "Reference" if reference else "Histogram withheld or unavailable"
        cells = "".join(f"<td>{escape(str(v)) if v is not None else '—'}</td>" for v in values)
        rows.append(f"<tr><th>{escape(metric)}</th>{cells}</tr>")
    return (
        "<table style='border-collapse:separate;border-spacing:1em 0'>"
        f"<thead><tr><th>Metric</th>{headings}</tr></thead><tbody>{''.join(rows)}</tbody></table>"
    )


def prompt_comparison(previous, current):
    """Show what the learner actually sent and what each completed job measured."""
    results = {}
    prompts = []
    for label, (provider, prompt, metrics) in (("Previous", previous), ("Current", current)):
        name = f"{label} · {provider}"
        results[name] = metrics
        prompts.append(
            f"<details><summary>{escape(name)} prompt</summary>"
            f"<pre style='white-space:pre-wrap'>{escape(prompt)}</pre></details>"
        )
    return "<h4>Compare your last two runs</h4>" + "".join(prompts) + results_table(results)


def rerun_and_compare(project, exercise, root, progress, *, on_first_run=None, credentials=None, inputs=None):
    """Run both jobs with the kernel's Python, separate workspaces and no agent invocation."""
    progress("Preparing the comparison")
    env = subprocess_env()
    source = project / "source" if exercise not in RESULTS else project
    args = _reference_command(exercise, inputs, root / "reference")
    results = {}
    note = ""
    first = project / "workspace"
    if first.is_dir():
        progress("Checking the original agent results")
        try:
            results["Agent run (unverified)"] = measure_run(exercise, first, env, credentials=credentials)
        except CredentialInResult:
            raise
        except (ValueError, KeyError, subprocess.SubprocessError) as error:
            note = f"<p>Original run unavailable for comparison. {escape(redact(str(error), credentials))}</p>"

    def run(label, folder, arguments, workspace):
        progress(f"Running the {label}")
        _run(folder, arguments, workspace, env)
        progress(f"Checking results for the {label}")
        return measure_run(exercise, workspace, env, credentials=credentials)

    generated_label = "Generated rerun" if results else "Generated"
    results[generated_label] = run("generated job (1 of 2)", source, [], root / "generated")
    results["Hand-written"] = run("hand-written job (2 of 2)", root / "reference", args, root / "manual")
    if exercise == "pytorch" and all("Final accuracy · site-2" in values for values in results.values()):
        note += (
            "<p>Final accuracy uses the saved global model and 100 evaluation images per site. "
            "Do the generated and hand-written jobs agree?</p>"
        )
    if exercise == "huggingface":
        note += (
            "<p>Compare eval_loss and eval_accuracy for each site before local training. "
            "Each validation set has one sentence, so site accuracy is either 0 or 1. "
            "Can the two runs have the same average accuracy but different losses?</p>"
        )
    table = results_table(results)
    if on_first_run:
        note += on_first_run(results[generated_label])
    return table + note


def compare_button(project, exercise, *, on_first_run=None, credentials=None, inputs=None):
    """Keep progress and results visible even inside the exercise's output widget."""
    import ipywidgets as widgets

    progress = Progress("Comparison")
    results = widgets.HTML()
    logs = widgets.HTML()
    controls = widgets.HBox(layout=widgets.Layout(flex_flow="row wrap"))

    def show_button(label):
        button = widgets.Button(description=label, layout=widgets.Layout(width="185px"))
        button.on_click(compare)
        controls.children = (button, progress.widget)

    def compare(button):
        nonlocal on_first_run
        # A second click can already be queued in the kernel. Only a fresh button can start another run.
        button.on_click(compare, remove=True)
        button.disabled = True
        button.description = "Comparing…"
        results.value = logs.value = ""
        retry = "Try again"
        try:
            with progress.track("Both jobs finished") as report:
                root = Path(tempfile.mkdtemp(prefix="nvflare-comparison-", dir=Path.home()))
                logs.value = (
                    "Workspaces and logs (<code>generated.log</code>, <code>manual.log</code>) "
                    f"in <code>{escape(str(root))}</code>. Delete this folder when you no longer need the results."
                )
                results.value = rerun_and_compare(
                    project, exercise, root, report, on_first_run=on_first_run, credentials=credentials, inputs=inputs
                )
                on_first_run = None
                retry = "Run again"
        except KeyboardInterrupt:
            pass  # Progress already shows the interruption.
        except Exception as exc:
            results.value = escape(redact(str(exc), credentials))
        finally:
            show_button(retry)
            button.close()

    show_button("Rerun and compare" if (project / "workspace").is_dir() else "Run and compare")
    panel_print(
        "Review the code first. This runs both jobs locally with your Python environment, without calling an agent."
    )
    panel_display(widgets.VBox([controls, results, logs]))
