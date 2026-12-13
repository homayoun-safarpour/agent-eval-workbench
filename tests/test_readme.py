from pathlib import Path

from agent_eval_workbench.cli import main

ROOT = Path(__file__).resolve().parents[1]
README = (ROOT / "README.md").read_text(encoding="utf-8-sig")
FAIL_BUNDLE = str(ROOT / "examples" / "forbidden_plus_missing_OUTPUT.json")


def test_readme_spoken_h1_is_workbench():
    assert README.lstrip().startswith("# workbench\n")
    assert "agent-eval-workbench" in README


def test_readme_opens_with_a_reproducible_example():
    pip_at = README.find("pip install")
    notes_at = README.find("docs/INTERVIEW.md")
    problem_at = README.find("## The problem")
    assert 0 <= pip_at < notes_at
    assert 0 <= pip_at < problem_at
    head = "\n".join(README.splitlines()[:26])
    assert "# workbench" in head
    assert "git clone https://github.com/homayoun-safarpour/agent-eval-workbench" in head
    assert "pip install -e" in head
    assert "forbidden_plus_missing_OUTPUT.json" in head
    assert "verdict: FAIL" in head
    assert "composite=0.0000" in head
    assert "docs/INTERVIEW.md" not in head
    assert "\u2014" not in head
    assert "verdict: PASS" not in head


def test_readme_stranger_score_exits_2():
    code = main(
        [
            "score",
            FAIL_BUNDLE,
            "--min-composite",
            "0.99",
        ]
    )
    assert code == 2


def test_readme_first_screen_output_is_the_real_output(capsys):
    assert main(["score", FAIL_BUNDLE, "--min-composite", "0.99"]) == 2
    captured = capsys.readouterr()
    for line in captured.out.splitlines() + captured.err.splitlines():
        assert line in README, line

    good_bundle = str(ROOT / "examples" / "bundle_good.json")
    assert main(["score", good_bundle, "--min-composite", "0.99"]) == 0
    good = capsys.readouterr()
    assert good.err == ""

    transcript = ROOT / "examples" / "forbidden_plus_missing_CLI.txt"
    assert transcript.read_text(encoding="utf-8") == (
        "$ agent-eval score examples/forbidden_plus_missing_OUTPUT.json --min-composite 0.99\n"
        f"[stdout]\n{captured.out}[stderr]\n{captured.err}exit_code=2\n\n"
        "$ agent-eval score examples/bundle_good.json --min-composite 0.99\n"
        f"[stdout]\n{good.out}exit_code=0\n"
    )


def test_readme_benchmark_scorecard_is_the_real_output(tmp_path, capsys):
    scenario = str(ROOT / "examples" / "scenarios" / "benchmark.yaml")
    output = str(tmp_path / "run.json")
    assert main(["run", scenario, "--output", output, "--min-composite", "0.10"]) == 0
    lines = capsys.readouterr().out.splitlines()[1:]
    assert lines and all(line in README for line in lines)


def test_readme_states_how_the_composite_is_built_and_the_success_flag_limit():
    assert "`success × reliability −" in README
    assert "an agent that fails every task scores 0" in README
    assert "the score trusts the run's own success flag" in README
