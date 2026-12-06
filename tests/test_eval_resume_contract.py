"""Offline checks for the pinned SWE-bench resume boundary."""

import ast
import importlib.util
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier
from types import ModuleType

import pytest


ROOT = Path(__file__).resolve().parents[1]


def test_output_layout_does_not_include_tool_preset() -> None:
    path = ROOT / "benchmarks/utils/evaluation_utils.py"
    tree = ast.parse(path.read_text())
    function = next(
        item
        for item in tree.body
        if isinstance(item, ast.FunctionDef)
        and item.name == "construct_eval_output_dir"
    )
    parameters = {arg.arg for arg in function.args.args}
    assert {"model_name", "max_iterations", "eval_note"} <= parameters
    assert "tool_preset" not in parameters


def load_contract() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "resume_contract", ROOT / "benchmarks/swebench/resume_contract.py"
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_manifest_accepts_same_settings_and_rejects_drift(tmp_path: Path) -> None:
    contract_module = load_contract()
    ensure_resume_contract = contract_module.ensure_resume_contract
    build_manifest = contract_module.build_manifest

    prompt = tmp_path / "prompt"
    prompt.write_text("Fix the issue.")
    output = tmp_path / "output"
    output.mkdir()
    arguments = {"prompt_path": str(prompt), "tool_preset": "default"}
    model = {"model": "fixture-model", "api_key": "private"}
    contract = build_manifest(arguments, model, enable_condenser=False)
    ensure_resume_contract(output, contract)
    ensure_resume_contract(output, contract)
    original = (output / "resume-contract.json").read_text()
    assert "private" not in original
    prompt.write_text("Fix the issue and add a test.")
    arguments["tool_preset"] = "planning"
    changed = build_manifest(arguments, model, enable_condenser=False)
    with pytest.raises(
        contract_module.ResumeContractError, match="prompt_path_sha256, tool_preset"
    ):
        ensure_resume_contract(output, changed)
    assert (output / "resume-contract.json").read_text() == original


def test_swebench_checks_contract_before_inference() -> None:
    tree = ast.parse((ROOT / "benchmarks/swebench/run_infer.py").read_text())
    main = next(
        n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "main"
    )
    calls = {
        n.func.id: n.lineno
        for n in ast.walk(main)
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
    }
    assert calls["ensure_resume_contract"] < calls["SWEBenchEvaluation"]


def test_invalid_and_legacy_output_are_preserved(tmp_path: Path) -> None:
    module = load_contract()
    output = tmp_path / "output.jsonl"
    output.write_text('{"instance_id":"completed"}\n')
    with pytest.raises(module.ResumeContractError, match="no resume manifest"):
        module.ensure_resume_contract(tmp_path, {"schema": 1})
    assert output.read_text() == '{"instance_id":"completed"}\n'

    manifest = tmp_path / module.MANIFEST
    manifest.write_text("{")
    with pytest.raises(module.ResumeContractError, match="Invalid resume manifest"):
        module.ensure_resume_contract(tmp_path, {"schema": 1})
    assert manifest.read_text() == "{"


def test_failed_atomic_install_allows_restart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    module = load_contract()

    def fail_install(source: Path, target: Path) -> None:
        raise OSError("simulated interrupted write")

    with monkeypatch.context() as context:
        context.setattr(module.os, "link", fail_install)
        with pytest.raises(OSError, match="interrupted"):
            module.ensure_resume_contract(tmp_path, {"schema": 1})
    assert list(tmp_path.iterdir()) == []
    module.ensure_resume_contract(tmp_path, {"schema": 1})


@pytest.mark.parametrize("right_preset", ["default", "planning"])
def test_concurrent_manifest_install(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, right_preset: str
) -> None:
    module = load_contract()
    link = module.os.link
    simultaneous_install = Barrier(2, timeout=5)

    def collide(source: Path, destination: Path) -> None:
        simultaneous_install.wait()
        link(source, destination)

    monkeypatch.setattr(module.os, "link", collide)

    def try_install(preset: str) -> tuple[str, bool]:
        manifest = {"schema": 1, "tool_preset": preset}
        try:
            module.ensure_resume_contract(tmp_path, manifest)
        except module.ResumeContractError as error:
            assert "tool_preset" in str(error)
            return preset, False
        return preset, True

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(try_install, ["default", right_preset]))

    admitted = [preset for preset, passed in results if passed]
    assert len(admitted) == (2 if right_preset == "default" else 1)
    manifest = json.loads((tmp_path / module.MANIFEST).read_text())
    assert admitted == [manifest["tool_preset"]] * len(admitted)
    assert sorted(item.name for item in tmp_path.iterdir()) == [module.MANIFEST]

    module.ensure_resume_contract(tmp_path, manifest)
    refused = [preset for preset, passed in results if not passed]
    for preset in refused:
        with pytest.raises(module.ResumeContractError, match="tool_preset"):
            module.ensure_resume_contract(
                tmp_path, {"schema": 1, "tool_preset": preset}
            )
    assert json.loads((tmp_path / module.MANIFEST).read_text()) == manifest
