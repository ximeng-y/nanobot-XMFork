import json
import subprocess
from pathlib import Path

import pytest
import yaml

from scripts.ci_scope import DOCKER, PYTHON, classify_paths

WORKFLOWS = Path(__file__).resolve().parents[2] / ".github/workflows"


def workflow(name):
    return yaml.load((WORKFLOWS / name).read_text(encoding="utf-8"), Loader=yaml.BaseLoader)


def docker_step(name):
    return next(step for step in workflow("docker-release.yml")["jobs"]["publish"]["steps"]
                if step.get("name") == name)


def inline_python(step):
    return step["run"].split("python3 - <<'PY'\n", 1)[1].rsplit("\nPY", 1)[0]


def test_fork_docker_release_selects_the_exact_tag_and_docker_checks():
    release = workflow("docker-release.yml")
    assert release["on"]["push"]["tags"] == ["v*-xm.*"]
    assert release["on"]["workflow_dispatch"]["inputs"]["tag"]["required"] == "true"
    checkout = next(step for step in release["jobs"]["publish"]["steps"]
                    if step.get("uses") == "actions/checkout@v4")
    assert checkout["with"]["ref"] == "refs/tags/${{ steps.version.outputs.tag }}"
    assert checkout["with"]["persist-credentials"] == "false"
    selected = classify_paths([".github/workflows/docker-release.yml"])["outputs"]
    assert {name for name, required in selected.items() if required} == PYTHON | DOCKER


def test_fork_docker_release_resolves_package_version_and_registry(monkeypatch, tmp_path):
    output = tmp_path / "output"
    monkeypatch.setenv("TAG", "v0.4.2-xm.3")
    monkeypatch.setenv("GITHUB_REPOSITORY", "example/nanobot-XMFork")
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    exec(compile(inline_python(docker_step("Resolve Fork image version")), "<docker-release>", "exec"), {})
    assert output.read_text(encoding="utf-8").splitlines() == [
        "tag=v0.4.2-xm.3",
        "version=0.4.2+xm.3",
        "image=ghcr.io/example/nanobot-xmfork",
    ]


@pytest.mark.parametrize("tag", ["main", "v0.4.2", "v0.4.2-xm.3\nimage=other"])
def test_fork_docker_release_rejects_non_fork_dispatch_inputs(monkeypatch, tmp_path, tag):
    monkeypatch.setenv("TAG", tag)
    monkeypatch.setenv("GITHUB_REPOSITORY", "example/nanobot-XMFork")
    monkeypatch.setenv("GITHUB_OUTPUT", str(tmp_path / "output"))
    with pytest.raises(SystemExit, match="existing vX.Y.Z-xm.N Fork tag"):
        exec(compile(inline_python(docker_step("Resolve Fork image version")), "<docker-release>", "exec"), {})


@pytest.mark.parametrize("package_version", ["0.4.2+xm.3", "0.4.2+xm.2"])
def test_fork_docker_release_checks_tagged_package_version(monkeypatch, tmp_path, package_version):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("VERSION", "0.4.2+xm.3")
    (tmp_path / "pyproject.toml").write_text(f'[project]\nversion = "{package_version}"\n', encoding="utf-8")
    code = compile(inline_python(docker_step("Verify tagged source version")), "<docker-release>", "exec")
    if package_version == "0.4.2+xm.3":
        exec(code, {})
    else:
        with pytest.raises(SystemExit, match="tag and Python package version do not match"):
            exec(code, {})


def test_fork_docker_release_checks_built_image_before_pushing():
    steps = workflow("docker-release.yml")["jobs"]["publish"]["steps"]
    names = [step.get("name") for step in steps]
    assert names.index("Build gateway and WebUI image") < names.index("Check built package version")
    assert names.index("Check built package version") < names.index("Publish image to GHCR")
    assert "--platform linux/amd64" in docker_step("Build gateway and WebUI image")["run"]
    assert 'actual == os.environ["EXPECTED_VERSION"]' in docker_step("Check built package version")["run"]
    attach = docker_step("Attach image instructions to Release")["run"]
    assert 'if ! gh release view "$TAG" --repo "$GITHUB_REPOSITORY"' in attach
    assert '--verify-tag --draft' in attach
    assert 'gh release upload "$TAG" .XMTEMP/docker-release/docker-image.txt' in attach


def test_fork_docker_release_asset_contains_pinned_pull_instructions(monkeypatch, tmp_path):
    image = "ghcr.io/example/nanobot-xmfork"
    tag = "v0.4.2-xm.3"
    pinned = f"{image}@sha256:{'a' * 64}"

    def check_output(command, *, text):
        assert text is True
        if command == ["docker", "image", "inspect", f"{image}:{tag}"]:
            return json.dumps([{"RepoDigests": [pinned]}])
        assert command == ["git", "rev-parse", "HEAD"]
        return f"{'b' * 40}\n"

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("IMAGE", image)
    monkeypatch.setenv("TAG", tag)
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(tmp_path / "summary"))
    monkeypatch.setattr(subprocess, "check_output", check_output)
    exec(compile(inline_python(docker_step("Prepare Release image instructions")), "<docker-release>", "exec"), {})
    asset = (tmp_path / ".XMTEMP/docker-release/docker-image.txt").read_text(encoding="utf-8")
    assert f"Docker image: {image}:{tag}" in asset
    assert f"Pinned image: {pinned}" in asset
    assert "Platform: linux/amd64" in asset
    assert f"Source commit: {'b' * 40}" in asset
    assert f"docker pull {pinned}" in asset
    assert f"docker pull {pinned}" in (tmp_path / "summary").read_text(encoding="utf-8")


def test_native_consumers_receive_immutable_producer_ids():
    jobs = workflow("release-candidate.yml")["jobs"]
    key = "candidate_artifact_id"
    step = "native_input"
    producer = jobs["candidate"]
    assert producer["outputs"][key] == "${{ steps." + step + ".outputs.artifact-id }}"
    upload = next(item for item in producer["steps"] if item.get("id") == step)
    assert upload["uses"] == "actions/upload-artifact@v4"
    assert jobs["native"]["with"][key] == "${{ needs.candidate.outputs." + key + " }}"
    consumer = workflow("native-acceptance.yml")["jobs"]["native"]
    download = next(item for item in consumer["steps"] if item.get("uses") == "actions/download-artifact@v4")
    assert "inputs." + key in download["with"]["artifact-ids"]
    assert "name" not in download["with"]
    assert download["with"]["merge-multiple"] == "true"


def test_candidate_executes_all_five_native_wheels_without_expanding_pr_matrix():
    native = workflow("native-acceptance.yml")
    assert native["jobs"]["native"]["strategy"]["matrix"]["include"] == "${{ fromJSON(inputs.platforms) }}"
    defaults = json.loads(native["on"]["workflow_call"]["inputs"]["platforms"]["default"])
    assert {item["target"] for item in defaults} == {"linux-x64", "win32-x64"}
    candidate = workflow("release-candidate.yml")["jobs"]["native"]["with"]
    assert candidate["candidate"] == "true"
    assert {(item["os"], item["target"], item["wheel_tag"]) for item in json.loads(candidate["platforms"])} == {
        ("ubuntu-latest", "linux-x64", "manylinux_2_17_x86_64"),
        ("ubuntu-24.04-arm", "linux-arm64", "manylinux_2_17_aarch64"),
        ("windows-latest", "win32-x64", "win_amd64"),
        ("macos-15", "darwin-arm64", "macosx_13_0_arm64"),
        ("macos-15-intel", "darwin-x64", "macosx_13_0_x86_64"),
    }


def test_accepted_handoff_uses_the_producer_id_and_requires_native_success():
    jobs = workflow("release-candidate.yml")["jobs"]
    assert jobs["candidate"]["outputs"]["prepared_artifact_id"] == "${{ steps.prepared.outputs.artifact-id }}"
    verified = jobs["verified"]
    assert set(verified["needs"]) == {"plan", "candidate", "native"}
    gate = verified["steps"][0]
    assert gate["env"]["NATIVE_RESULT"] == "${{ needs.native.result }}"
    assert gate["run"] == 'test "$BUILD_RESULT" = success && test "$NATIVE_RESULT" = success'
    download = next(item for item in verified["steps"] if item.get("uses") == "actions/download-artifact@v4")
    assert download["with"]["artifact-ids"] == "${{ needs.candidate.outputs.prepared_artifact_id }}"
    assert download["with"]["merge-multiple"] == "true"
    assert "name" not in download["with"]


def test_ci_runs_for_distinct_revisions_do_not_cancel_each_other():
    concurrency = workflow("ci.yml")["concurrency"]
    assert concurrency["group"] == "${{ github.workflow }}-${{ github.ref }}-${{ github.sha }}"
    assert concurrency["cancel-in-progress"] == "true"


def test_windows_installer_matrix_has_an_independent_required_job():
    jobs = workflow("ci.yml")["jobs"]
    installer = jobs["windows_installers"]
    assert installer["runs-on"] == "windows-latest"
    assert "native_required" in installer["if"] and "python_required" in installer["if"]
    assert "github.event_name != 'push'" in installer["if"]
    commands = [step.get("run", "") for step in installer["steps"]]
    assert any("tests/test_install_scripts.py" in command and "-n 2" in command for command in commands)
    assert not any("tests/test_install_scripts.py" in step.get("run", "")
                   for step in jobs["windows_process"]["steps"])
    assert "windows_installers" in jobs["required"]["needs"]


def test_windows_gateway_stop_checks_run_serially_without_losing_coverage():
    job = workflow("ci.yml")["jobs"]["test"]
    path = "tests/test_update_stop.py"
    for item in job["strategy"]["matrix"]["include"]:
        assert (f"--ignore={path}" in item["pytest_args"]) == (item["os"] == "windows-latest")
    steps = [step for step in job["steps"] if path in step.get("run", "").split()]
    assert len(steps) == 1
    assert steps[0]["if"] == "runner.os == 'Windows'"
    assert "-n" not in steps[0]["run"].split()


def test_webui_full_suite_lanes_run_in_parallel_and_are_all_required():
    jobs = workflow("ci.yml")["jobs"]
    lanes = {"webui_checks", "webui_build", "webui_unit", "webui_browser"}
    assert set(jobs["webui"]["needs"]) == {"changes", *lanes}
    assert lanes <= set(jobs["required"]["needs"])
    for name in lanes:
        assert jobs[name]["needs"] == "changes"
    strategy = jobs["webui_browser"]["strategy"]
    assert strategy["fail-fast"] == "false"
    assert strategy["matrix"]["shard"] == ["1", "2", "3", "4"]


def test_webui_coverage_runs_the_full_suite_and_retains_native_reports():
    steps = workflow("ci.yml")["jobs"]["webui_unit"]["steps"]
    run = next(step for step in steps if step.get("name") == "Run all unit tests with original coverage thresholds")
    assert run["run"] == (
        "bun run test:coverage --reporter=default --reporter=json "
        "--outputFile.json=test-results/unit/results.json"
    )
    upload = next(step for step in steps if step.get("uses") == "actions/upload-artifact@v4")
    assert upload["if"] == "always()"
    assert "webui/coverage/coverage-summary.json" in upload["with"]["path"].splitlines()
    assert upload["with"]["if-no-files-found"] == "error"
