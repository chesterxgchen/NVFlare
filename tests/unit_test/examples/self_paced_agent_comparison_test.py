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

"""Result validation, local execution and comparison for the Agent Skills notebook."""

import json
import subprocess
from pathlib import Path
from unittest.mock import Mock

import pytest

from nvflare.tool.agent import coding_agent_runner


@pytest.fixture
def compare(monkeypatch):
    code = (
        Path(__file__).resolve().parents[3]
        / "examples/tutorials/self-paced-training/part-1_federated_learning_introduction"
        / "chapter-2_develop_federated_learning_applications/02.5_agent_skills/code"
    )
    monkeypatch.syspath_prepend(str(code))
    import compare_runs

    return compare_runs


def test_comparison_uses_fresh_results_and_both_site_weights(compare, tmp_path):
    file = tmp_path / "job/server/simulate_job/metrics/round_metrics.jsonl"
    file.parent.mkdir(parents=True)
    row = {
        "round": 0,
        "sites": [{"name": "site-2", "weight": 7}, {"name": "site-1", "weight": 7}],
        "aggregated_metrics": [{"name": "accuracy", "value": 70.0}],
    }
    file.write_text(json.dumps(row))
    metrics = compare.measure_run("pytorch", tmp_path, {})
    assert metrics == {
        "Round 1 · accuracy": 70.0,
        "Round 1 · site-1 · accuracy": "missing",
        "Round 1 · site-2 · accuracy": "missing",
        "Round 1 · weights": "site-1=7, site-2=7",
    }
    with pytest.raises(ValueError, match="Expected one"):
        compare.measure_run("pytorch", tmp_path / "empty", {})
    table = compare.results_table({"Generated rerun": metrics, "Hand-written": {"Round 1 · accuracy": 69.0}})
    assert "70.0" in table and "69.0" in table and "—" in table
    table = compare.results_table({"Previous": {"Final accuracy · site-1": "20%"}, "Current": metrics})
    assert table.index("Round 1") < table.index("Final accuracy")


@pytest.mark.parametrize(
    "exercise,site,name,value",
    [
        ("pytorch", False, "accuracy", True),
        ("pytorch", True, "accuracy", "70"),
        ("lightning", True, "val_acc", False),
        ("lightning", False, "val_loss", True),
        ("huggingface", True, "eval_loss", "unknown"),
        ("huggingface", False, "eval_accuracy", float("nan")),
        ("pytorch", False, "split", "validation"),
        ("pytorch", True, "extra", ["invalid"]),
        ("pytorch", True, "extra", float("inf")),
    ],
)
def test_reject_invalid_lesson_scores_and_unsupported_auxiliary_metrics(compare, tmp_path, exercise, site, name, value):
    path = tmp_path / "job/server/simulate_job/metrics/round_metrics.jsonl"
    path.parent.mkdir(parents=True)
    row = {
        "round": 0,
        "sites": [{"name": "site-1", "metrics": []}],
        "aggregated_metrics": [{"name": "loss", "value": 1}],
    }
    group = row["sites"][0]["metrics"] if site else row["aggregated_metrics"]
    group.append({"name": name, "value": value})
    path.write_text(json.dumps(row))
    with pytest.raises(ValueError, match="round_metrics.jsonl"):
        compare.measure_run(exercise, tmp_path)


@pytest.mark.parametrize(
    "failures, failed, readable", [({"train": 1}, 1, 1024), ({"train": 0}, 0, 1025), ({}, "unavailable", "unavailable")]
)
def test_image_counts_include_only_reported_load_failures(compare, tmp_path, failures, failed, readable):
    file = tmp_path / "job/server/simulate_job/statistics/image_stats.json"
    file.parent.mkdir(parents=True)
    values = {"count": {"Global": {"train": 1025}}, "histogram": {"Global": {"train": [[0, 256, 16384]]}}}
    if failures:
        values["failure_count"] = {"Global": failures}
    file.write_text(json.dumps({"intensity": values}))
    assert compare.measure_run("image", tmp_path) == {
        "Discovered images": 1025,
        "Load failures": failed,
        "Readable images": readable,
        "Bins": 1,
        "Intensity histogram": [[0, 256, 16384]],
        "Pixels": 16384,
    }


@pytest.mark.parametrize(
    "rounds",
    [[0, 0], [0, 2], [1], [], [False], [0.0]],
)
def test_preview_and_comparison_reject_invalid_rounds(compare, tmp_path, rounds, monkeypatch):
    record = Mock()

    def write(folder, args, workspace, env):
        path = workspace / "job/server/simulate_job/metrics/round_metrics.jsonl"
        path.parent.mkdir(parents=True)
        row = {"sites": [{"name": "site-1"}], "aggregated_metrics": [{"name": "acc", "value": 0.8}]}
        path.write_text("\n".join(json.dumps(dict(row, round=i)) for i in rounds))

    write(None, None, tmp_path / "preview", None)
    with pytest.raises(ValueError, match="job/server/simulate_job/metrics/round_metrics.jsonl"):
        compare.read_result("pytorch", tmp_path / "preview", optional=True)
    monkeypatch.setattr(compare, "_run", write)
    with pytest.raises(ValueError, match="round_metrics.jsonl"):
        compare.rerun_and_compare(tmp_path, "pytorch", tmp_path, Mock(), on_first_run=record)
    record.assert_not_called()


@pytest.mark.parametrize(
    "exercise,content",
    [
        ("pytorch", {"round": 0, "sites": [], "aggregated_metrics": []}),
        ("lightning", {"round": 0, "sites": [{"name": "site-1"}], "aggregated_metrics": []}),
        ("image", {}),
        ("tabular", {}),
        ("image", {"intensity": {"count": {}, "histogram": {"Global": {"train": [[0, 1]]}}}}),
    ],
)
def test_empty_or_malformed_measurements_identify_the_report(compare, tmp_path, exercise, content):
    name = compare.RESULTS.get(exercise, "round_metrics.jsonl")
    path = tmp_path / "job/server/simulate_job/results" / name
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(content))
    with pytest.raises(ValueError, match=name):
        compare.measure_run(exercise, tmp_path)


@pytest.mark.parametrize(
    "other,message",
    [
        ([[0, 1, 0], [1, 2, 16]], "largest count difference 16"),
        ([[0, 1, 16], [1, 2, 0]], "largest count difference 0"),
        ([[0, 2, 16]], "Different bin counts"),
        ([[0, 1, 16], [1, 3, 0]], "Different bin edges"),
        ([], "Histogram withheld"),
    ],
)
def test_image_comparison_distinguishes_equal_pixel_totals(compare, tmp_path, other, message):
    file = tmp_path / "job/server/simulate_job/statistics/image_stats.json"
    file.parent.mkdir(parents=True)

    def measure(bins):
        values = {"count": {"Global": {"train": 1}}}
        if bins:
            values["histogram"] = {"Global": {"train": bins}}
        file.write_text(json.dumps({"intensity": values}))
        return compare.measure_run("image", tmp_path)

    reference = measure([[0, 1, 16], [1, 2, 0]])
    generated = measure(other)
    assert message in compare.results_table({"Generated": generated, "Hand-written": reference})
    assert message in compare.prompt_comparison(("pi", "First", reference), ("codex", "Second", generated))


def test_reference_tabular_loader_receives_all_site_two_rows(compare, tmp_path):
    inputs = {site: b"31, Private\n" for site in ("site-1", "site-2")}
    folder = tmp_path / "handwritten"
    assert compare._reference_command("tabular", inputs, folder) == ["--data_root_dir", str(folder / "data")]
    assert (folder / "data/site-1/data.csv").read_bytes() == b"31, Private\n"
    assert (folder / "data/site-2/data.csv").read_bytes().splitlines()[1:] == [b"31, Private"]


@pytest.mark.parametrize("status", [0, 1, subprocess.TimeoutExpired("job.py", 1), KeyboardInterrupt()])
def test_rerun_uses_kernel_and_cleans_up_on_exit(compare, monkeypatch, tmp_path, status):
    process = Mock()
    process.wait.side_effect = [status]
    run = Mock(return_value=process)
    monkeypatch.setattr(compare.subprocess, "Popen", run)
    stop = Mock()
    monkeypatch.setattr(coding_agent_runner, "_stop", stop)
    workspace = tmp_path / "generated"
    if isinstance(status, subprocess.TimeoutExpired):
        with pytest.raises(TimeoutError, match="timed out.*generated.log"):
            compare._run(tmp_path, [], workspace, {})
    elif isinstance(status, KeyboardInterrupt):
        with pytest.raises(KeyboardInterrupt):
            compare._run(tmp_path, [], workspace, {})
    elif status:
        with pytest.raises(RuntimeError, match="Generated job exited with status 1.*generated.log"):
            compare._run(tmp_path, [], workspace, {})
    else:
        compare._run(tmp_path, [], workspace, {})
    assert list(run.call_args.args[0][-3:]) == [compare.sys.executable, "-u", "job.py"]
    assert run.call_args.kwargs["env"]["NVFLARE_SIMULATOR_WORKSPACE_ROOT"] == str(workspace)
    assert run.call_args.kwargs["start_new_session"]
    process.wait.assert_called_once_with(timeout=900)
    stop.assert_called_once_with(process)


@pytest.mark.parametrize(
    "recipe,reason,hint",
    [
        ("FedAvgRecipe", "missing 1 required keyword-only argument: 'min_clients'", "min_clients=2"),
        ("ScaffoldRecipe", "missing 1 required keyword-only argument: 'min_clients'", None),
        ("FedStatsRecipe", "got an unexpected keyword argument 'min_noise'", "default privacy filters"),
        ("FedStatsRecipe", "got an unexpected keyword argument 'max_noise'", "default privacy filters"),
        ("FedStatsRecipe", "got an unexpected keyword argument 'other'", None),
        ("OtherFedStatsRecipe", "got an unexpected keyword argument 'min_noise'", None),
    ],
)
def test_comparison_limits_hints_to_matching_recipe_errors(compare, monkeypatch, tmp_path, recipe, reason, hint):

    def launch(*args, stdout, **kwargs):
        stdout.write(b"private output" * 500)
        stdout.write(f"\nTypeError: {recipe}.__init__() {reason}\n".encode())
        return Mock(wait=Mock(return_value=1))

    monkeypatch.setattr(compare.subprocess, "Popen", launch)
    monkeypatch.setattr(coding_agent_runner, "_stop", Mock())
    with pytest.raises(RuntimeError) as error:
        compare._run(tmp_path, [], tmp_path / "generated", {})
    message = str(error.value)
    assert "generated.log" in message and "private output" not in message and reason not in message
    if hint:
        assert hint in message and recipe in message and "Try again" in message
        assert str(tmp_path / "job.py") in message
    else:
        assert "Try again" not in message and "min_clients=2" not in message and "min_noise" not in message


def test_comparison_reports_each_stage_before_the_work(compare, monkeypatch, tmp_path):
    (tmp_path / "workspace").mkdir()
    events = []

    def measure(exercise, workspace, env, *, credentials):
        events.append(workspace.name)
        return {"Accuracy": "70%"}

    monkeypatch.setattr(compare, "measure_run", measure)
    monkeypatch.setattr(compare, "_run", lambda folder, args, workspace, env: events.append(workspace.name + ".log"))
    html = compare.rerun_and_compare(tmp_path, "pytorch", tmp_path, events.append)
    assert events == [
        "Preparing the comparison",
        "Checking the original agent results",
        "workspace",
        "Running the generated job (1 of 2)",
        "generated.log",
        "Checking results for the generated job (1 of 2)",
        "generated",
        "Running the hand-written job (2 of 2)",
        "manual.log",
        "Checking results for the hand-written job (2 of 2)",
        "manual",
    ]
    assert "Agent run (unverified)" in html and "Generated rerun" in html and "Hand-written" in html
    assert html.count("70%") == 3


@pytest.mark.parametrize(
    "error,expected",
    [(KeyboardInterrupt(), "Comparison interrupted"), (ValueError("<missing>"), "Comparison failed")],
)
def test_comparison_button_ignores_queued_clicks_and_allows_retry(compare, monkeypatch, tmp_path, error, expected):
    monkeypatch.setenv("HOME", str(tmp_path))
    widgets = Mock()
    widgets.Button.side_effect = lambda **kwargs: Mock(disabled=False, **kwargs)
    widgets.Label.side_effect = widgets.HTML.side_effect = Mock
    widgets.HBox.side_effect = lambda children=(), **kwargs: Mock(children=children)
    monkeypatch.setitem(compare.sys.modules, "ipywidgets", widgets)
    monkeypatch.setitem(compare.sys.modules, "IPython.display", Mock())
    run = Mock(side_effect=["<table>Results</table>", error, "<table>New results</table>"])
    active = []

    def simulate(*args, **kwargs):
        active.append(activity.value)
        return run(*args, **kwargs)

    monkeypatch.setattr(compare, "rerun_and_compare", simulate)
    compare.compare_button(tmp_path, "pytorch")
    controls, results, logs = widgets.VBox.call_args.args[0]
    first, indicator = controls.children
    activity, status, elapsed = indicator.children
    run.assert_not_called()
    callback = first.on_click.call_args.args[0]
    callback(first)
    first.on_click.assert_called_with(callback, remove=True)
    assert first.disabled and first.description == "Comparing…"
    assert "Comparison complete" in status.value and "elapsed" in elapsed.value and not activity.value
    assert "Results" in results.value and "generated.log" in logs.value
    second = controls.children[0]
    assert second is not first and not second.disabled
    second.on_click.call_args.args[0](second)
    assert expected in status.value and "Results" not in results.value and not activity.value
    if isinstance(error, ValueError):
        assert "&lt;missing&gt;" in results.value
    else:
        assert results.value == ""
    retry = controls.children[0]
    assert retry.description == "Try again" and not retry.disabled
    retry.on_click.call_args.args[0](retry)
    assert "Comparison complete" in status.value and "New results" in results.value
    assert all("<progress" in value and "Comparison running" in value for value in active)
    assert not activity.value
    assert len({c.args[2] for c in run.call_args_list}) == 3


def test_generated_job_must_exit_successfully_even_if_it_wrote_metrics(compare, monkeypatch, tmp_path):
    record = Mock()

    def launch(*args, env, **kwargs):
        path = Path(env["NVFLARE_SIMULATOR_WORKSPACE_ROOT"]) / "job/server/simulate_job/metrics/round_metrics.jsonl"
        path.parent.mkdir(parents=True)
        path.write_text('{"round":0,"aggregated_metrics":[{"name":"accuracy","value":70}],"sites":[]}')
        return Mock(wait=Mock(return_value=1))

    process = Mock(side_effect=launch)
    monkeypatch.setattr(compare.subprocess, "Popen", process)
    monkeypatch.setattr(coding_agent_runner, "_stop", Mock())
    with pytest.raises(RuntimeError, match="Generated job exited with status 1"):
        compare.rerun_and_compare(tmp_path, "pytorch", tmp_path, Mock(), on_first_run=record)
    process.assert_called_once()
    record.assert_not_called()


@pytest.mark.parametrize("target", ["workspace", "generated", "manual"])
def test_comparison_rejects_secrets_before_display_and_history(compare, tmp_path, monkeypatch, target):
    secret = "private-callback-token"
    project = tmp_path / "project"
    (project / "source").mkdir(parents=True)

    def write_result(workspace):
        result = workspace / "job/server/simulate_job/metrics/round_metrics.jsonl"
        result.parent.mkdir(parents=True)
        value = secret if workspace.name == target else 0.5
        row = {"round": 0, "aggregated_metrics": [{"name": "accuracy", "value": value}], "sites": [{"name": "site-1"}]}
        result.write_text(json.dumps(row).replace("callback", r"\u0063allback"))

    write_result(project / "workspace")
    monkeypatch.setattr(compare, "_run", lambda folder, args, workspace, env: write_result(workspace))
    record = Mock(return_value="")
    with pytest.raises(ValueError, match="credential") as exc:
        compare.rerun_and_compare(
            project, "pytorch", tmp_path, Mock(), on_first_run=record, credentials={"CUSTOM": secret}
        )
    assert secret not in str(exc.value)
    record.assert_not_called()


def test_first_local_comparison_records_only_the_generated_measurement(compare, tmp_path, monkeypatch):
    monkeypatch.setattr(compare, "_run", Mock())
    generated = {"accuracy": "70%"}
    manual = {"accuracy": "71%"}
    monkeypatch.setattr(compare, "measure_run", Mock(side_effect=[generated, manual]))
    save = Mock(return_value="<p>Compare prompts</p>")
    table = compare.rerun_and_compare(tmp_path, "pytorch", tmp_path, Mock(), on_first_run=save)
    assert "Generated" in table and "Hand-written" in table and "Compare prompts" in table
    assert "Agent run" not in table and "Generated rerun" not in table
    save.assert_called_once_with(generated)
