"""Measure the offline matching and drift checks with an existing output file."""

import importlib.util
from pathlib import Path
from statistics import median, quantiles
from tempfile import TemporaryDirectory
from time import perf_counter_ns


def main() -> None:
    root = Path(__file__).resolve().parents[1]
    spec = importlib.util.spec_from_file_location(
        "resume_contract", root / "benchmarks/swebench/resume_contract.py"
    )
    if not spec or not spec.loader:
        raise RuntimeError("Cannot load SWE-bench resume contract")
    contract = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(contract)
    baseline = contract.build_manifest(
        {"tool_preset": "default"}, {"model": "local-fixture"}, enable_condenser=False
    )
    changed = {**baseline, "tool_preset": "planning"}

    print("| Case | Iterations | p50 µs | p95 µs |")
    print("| --- | ---: | ---: | ---: |")
    with TemporaryDirectory() as temp:
        directory = Path(temp)
        contract.ensure_resume_contract(directory, baseline)
        with (directory / "output.jsonl").open("w") as results:
            for index in range(10_000):
                results.write(f'{{"instance_id":"fixture-{index}"}}\n')
        for name, settings in (("Matching", baseline), ("Changed", changed)):
            elapsed = []
            for _ in range(200):
                start = perf_counter_ns()
                try:
                    contract.ensure_resume_contract(directory, settings)
                except contract.ResumeContractError:
                    if name != "Changed":
                        raise
                else:
                    if name == "Changed":
                        raise AssertionError("Changed configuration was accepted")
                elapsed.append((perf_counter_ns() - start) / 1000)
            print(
                f"| {name} | {len(elapsed)} | {median(elapsed):.2f} | "
                f"{quantiles(elapsed, n=100)[94]:.2f} |"
            )


if __name__ == "__main__":
    main()
