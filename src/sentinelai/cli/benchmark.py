"""``sentinelai benchmark``: measure investigations on controlled, real failures."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

import typer
from rich.console import Console
from rich.markup import escape

from sentinelai.apps.benchmark import (
    BenchmarkError,
    RunConfig,
    load_results,
    load_scenarios,
    result_name,
    run_scenario,
    validate_scenario,
    write_results,
)
from sentinelai.config.settings import Settings

benchmark_app = typer.Typer(
    help="Measure investigation quality on controlled failures.", no_args_is_help=True
)
console = Console(highlight=False, soft_wrap=True)
ScenarioDir = Annotated[Path, typer.Option("--scenarios", help="Scenario folder.")]
Only = Annotated[list[str] | None, typer.Option("--only", help="Run only these scenario ids.")]


@benchmark_app.command("list")
def bench_list(scenarios: ScenarioDir = Path("benchmarks/scenarios")) -> None:
    """List the scenarios."""
    for s in load_scenarios(scenarios):
        console.print(f"{s.id}  {s.language:<10} {s.category:<14} {escape(s.title)}")


@benchmark_app.command("validate")
def bench_validate(
    scenarios: ScenarioDir = Path("benchmarks/scenarios"), only: Only = None
) -> None:
    """Check each scenario is sound (real error, location in trace, fair hidden test)."""
    settings = Settings()
    bad = 0
    for scenario in load_scenarios(scenarios, only or ()):
        try:
            problems = validate_scenario(scenario, settings)
        except Exception as exc:
            problems = [f"{type(exc).__name__}: {exc}"]
        if problems:
            bad += 1
            console.print(f"[red]FAIL[/red] {scenario.id}: " + escape("; ".join(problems)))
        else:
            console.print(f"[green]ok[/green]   {scenario.id}")
    raise typer.Exit(1 if bad else 0)


@benchmark_app.command("run")
def bench_run(
    provider: Annotated[
        str | None, typer.Option(help="Model provider (default: settings).")
    ] = None,
    model: Annotated[str | None, typer.Option(help="Model (default: settings).")] = None,
    sandbox: Annotated[bool, typer.Option(help="Reproduce and verify in the sandbox.")] = True,
    max_prompt_chars: Annotated[int, typer.Option(help="Evidence sent to the model.")] = 24_000,
    scenarios: ScenarioDir = Path("benchmarks/scenarios"),
    only: Only = None,
    out: Annotated[Path, typer.Option(help="Where to write results.")] = Path("benchmarks/results"),
    resume: Annotated[
        Path | None, typer.Option(help="Continue an interrupted run from its results JSON.")
    ] = None,
) -> None:
    """Run the benchmark and write JSON and Markdown results."""
    settings = Settings()
    config = RunConfig(
        provider or settings.llm_provider, model or settings.llm_model, sandbox, max_prompt_chars
    )
    try:
        selected = load_scenarios(scenarios, only or ())
    except BenchmarkError as exc:
        console.print(f"[red]error:[/red] {exc}")
        raise typer.Exit(2) from None
    console.print(
        f"running {len(selected)} scenario(s) with "
        f"{config.provider or 'no model'} {config.model or ''}"
    )
    results = load_results(resume) if resume else []
    done = {r.id for r in results if r.status == "ok"}
    results = [r for r in results if r.id in done]
    name = resume.stem if resume else result_name(config)
    for scenario in selected:
        if scenario.id in done:
            console.print(f"- {scenario.id} already done")
            continue
        console.print(f"- {scenario.id} {escape(scenario.title)}")
        result = run_scenario(scenario, settings, config, log=console.print)
        verdict = {True: "correct", False: "not correct", None: "n/a"}[result.fix_correct]
        status = (
            result.error
            if result.status != "ok"
            else (
                f"class {result.predicted_class} ({'ok' if result.class_correct else 'wrong'}), "
                f"repro {result.reproduction}, fix {result.fix_status}/{verdict}"
            )
        )
        console.print(f"  -> {escape(status)} [{result.seconds:.0f}s]")
        results.append(result)
        write_results(results, config, out, name)  # kept up to date: an interruption loses nothing
    json_path, md_path = write_results(results, config, out, name)
    console.print(f"\nresults: {md_path}\nraw data: {json_path}")
