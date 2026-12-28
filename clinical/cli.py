"""Command line: run the pipeline, ask a question, serve the API, or attack the pipeline with bad inputs."""

import argparse
import json
import sys
from pathlib import Path

import duckdb

from . import pipeline
from .ingest import BadInputFolder
from .query import Gate, Question, ask

ROOT = Path(__file__).resolve().parent.parent
RESEARCH_QUESTION = ROOT / "questions" / "metformin_hba1c.json"


def main() -> int:
    parser = argparse.ArgumentParser(prog="python -m clinical", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)

    run = commands.add_parser("run", help="build the clean dataset, then answer the research question")
    bad = commands.add_parser("bad-inputs", help="add bad rows to a copy of the data and show what happens")
    for command in (run, bad):
        command.add_argument("--data", type=Path, required=True, help="folder holding the four CSV files")
    ask_ = commands.add_parser("ask", help="answer a question written as a JSON file")
    ask_.add_argument("question", type=Path)
    serve = commands.add_parser("serve", help="start the query API and demo page")
    serve.add_argument("--port", type=int, default=8000)
    for command in (run, bad, ask_, serve):
        command.add_argument("--database", type=Path, default=ROOT / "output" / "clean.duckdb")
        command.add_argument("--key-file", type=Path, default=ROOT / ".secrets" / "pseudonym.key",
                             help="secret behind the made-up IDs, created on first use")
    args = parser.parse_args()

    try:
        if args.command == "run":
            _print_summary(pipeline.run(args.data, args.database, args.key_file))
            _print_answer(args.database, RESEARCH_QUESTION)
        elif args.command == "ask":
            _print_answer(args.database, args.question)
        elif args.command == "serve":
            import uvicorn
            from .api import create_app
            uvicorn.run(create_app(args.database), host="127.0.0.1", port=args.port, log_level="warning")
        else:
            from .bad_inputs import demonstrate
            return 0 if demonstrate(args.data, args.key_file) else 1
    except (BadInputFolder, ValueError, duckdb.IOException) as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1
    return 0


def _print_summary(summary: dict) -> None:
    print(f"\n{'FILE':<14}{'ROWS IN':>11}{'KEPT':>11}{'REJECTED':>11}")
    for name, n in summary["files"].items():
        print(f"{name:<14}{n['in']:>11,}{n['kept']:>11,}{n['rejected']:>11,}")
    print(f"\n{'RULE':<28}{'FILE':<14}{'ACTION':<10}{'ROWS':>10}  WHY")
    for file, rule, action, rows, why in summary["rules"]:
        print(f"{rule:<28}{file:<14}{action:<10}{rows:>10,}  {why}")
    print(f"\nPrivacy check passed: {summary['text_values_checked']:,} different text values, no raw identifier found.")


def _print_answer(database: Path, question_file: Path) -> None:
    question = Question.from_file(question_file)
    print(f"\n{json.loads(question_file.read_text()).get('question', question_file.name)}")
    with duckdb.connect(str(database), read_only=True) as con:
        result = ask(con, question, Gate())
    for step in result.get("steps", []):
        print(f"  {step.get('count', 'hidden'):>7}  {step['filter']}")
    print(f"ANSWER: {result['count']} patients" if result["status"] == "answered" else f"REFUSED: {result['reason']}")
