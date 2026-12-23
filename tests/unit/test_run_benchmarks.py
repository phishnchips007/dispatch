"""The benchmark plan and Job rendering. Mocked: nothing reaches a cluster."""

import importlib.util
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("run_benchmarks", ROOT / "scripts/run-benchmarks.py")
rb = importlib.util.module_from_spec(spec)
spec.loader.exec_module(rb)


def test_plan_is_36_interleaved_runs():
    runs = rb.plan()
    assert len(runs) == 36
    assert len({r["id"] for r in runs}) == 36
    # Each concurrency step alternates precision before moving on, and repeats are never back to back.
    assert [r["precision"] for r in runs[:4]] == ["bf16", "fp8", "bf16", "fp8"]
    assert [r["repeat"] for r in runs[::12]] == [1, 2, 3]


def test_prompts_rule():
    assert [rb.prompts(c) for c in rb.CONCURRENCY] == [100, 100, 100, 100, 160, 320]


def test_rendered_job_is_complete_and_runs_on_the_system_node():
    job = yaml.safe_load(
        rb.render({"id": "r1-fp8-c32", "precision": "fp8", "concurrency": 32, "prompts": 320})
    )
    text = yaml.safe_dump(job)
    assert "__" not in text.replace("__init__", "")
    pod = job["spec"]["template"]["spec"]
    assert pod["nodeSelector"] == {"atlas.dev/pool": "system"}
    (script,) = pod["containers"][0]["args"]
    assert "--max-concurrency 32" in script and "--num-prompts 320" in script
    assert "http://bench-fp8:8000" in script and "--served-model-name qwen3-8b-fp8" in script
    assert "revision='220b46e3b2180893580a4454f21f22d3ebb187d3'" in script


def test_script_and_server_manifest_pin_the_same_models_and_image():
    docs = list(
        yaml.safe_load_all((ROOT / "deploy/platform/workloads/bench-servers.yaml").read_text())
    )
    deployments = {d["metadata"]["name"]: d for d in docs if d["kind"] == "Deployment"}
    job_image = yaml.safe_load(rb.TEMPLATE.read_text())["spec"]["template"]["spec"]["containers"][
        0
    ]["image"]
    for name, model, revision, served in rb.SERVERS.values():
        (container,) = deployments[name]["spec"]["template"]["spec"]["containers"]
        assert container["args"][:3] == [
            model,
            f"--revision={revision}",
            f"--served-model-name={served}",
        ]
        assert container["image"] == job_image
        assert deployments[name]["spec"]["progressDeadlineSeconds"] >= 3600
    # Only the model differs between the two servers (one variable at a time).
    bf16, fp8 = (
        deployments[n]["spec"]["template"]["spec"]["containers"][0]["args"][3:] for n in deployments
    )
    assert bf16 == fp8
