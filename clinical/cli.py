"""Command line: run the pipeline, ask a question, serve the API, or attack the pipeline with bad inputs."""

import argparse
import logging
import signal
import sys
import threading
import traceback
from pathlib import Path
from typing import Any

from . import pipeline
from .database import open_dataset
from .errors import ClinicalError
from .query import Gate, ask, read_question

ROOT = Path(__file__).resolve().parent.parent
RESEARCH_QUESTION = ROOT / "questions" / "metformin_hba1c.json"


def main() -> int:
    """Returns the exit code: 0 done, 1 failed, 130 stopped by the user. Wrong arguments exit with 2."""
    args = _parse_arguments()
    _start_logging(args.verbose)
    if args.command == "serve":
        return _report_errors(args, threading.Event())  # uvicorn has its own way to stop
    stop_requested = threading.Event()

    def stop(*_: object) -> None:
        stop_requested.set()
        raise KeyboardInterrupt

    # Without this, `kill` would end the program before its temporary folders are removed.
    previous = {number: signal.signal(number, stop) for number in (signal.SIGINT, signal.SIGTERM)}
    try:
        return _report_errors(args, stop_requested)
    finally:
        for number, handler in previous.items():
            signal.signal(number, handler)


def _report_errors(args: argparse.Namespace, stop_requested: threading.Event) -> int:
    """Run the command and turn any error into one safe line and an exit code."""
    try:
        return _run_command(args)
    except (Exception, KeyboardInterrupt) as error:
        # A busy DuckDB reports Ctrl+C as an error of its own, so the error type alone is not enough.
        if stop_requested.is_set() or isinstance(error, KeyboardInterrupt):
            return _fail("Stopped. An existing dataset was not changed.", 130)
        return _fail(_safe_message(error))


def _safe_message(error: Exception) -> str:
    if isinstance(error, ClinicalError):
        return f"Error: {error}"
    if isinstance(error, OSError):
        return f"Error: {error.strerror or type(error).__name__}: {error.filename or 'no file name given'}"
    # The message is left out on purpose: database errors can quote the raw row they failed on.
    place = traceback.extract_tb(error.__traceback__)[-1]
    return (
        f"Error: unexpected {type(error).__name__} at {Path(place.filename).name}:{place.lineno}. "
        "The details are not shown because they could contain patient data."
    )


def _parse_arguments() -> argparse.Namespace:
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
        command.add_argument(
            "--key-file",
            type=Path,
            default=ROOT / ".secrets" / "pseudonym.key",
            help="secret behind the made-up IDs, created on first use",
        )
        command.add_argument("--verbose", action="store_true", help="also log stages, timings and row totals")
    return parser.parse_args()


def _run_command(args: argparse.Namespace) -> int:
    if args.command == "run":
        _print_summary(pipeline.run(args.data, args.database, args.key_file))
        _print_answer(args.database, RESEARCH_QUESTION)
    elif args.command == "ask":
        _print_answer(args.database, args.question)
    elif args.command == "serve":
        import uvicorn

        from .api import create_app

        # Requests are not logged: the address of a request holds the filters someone asked about.
        uvicorn.run(create_app(args.database), host="127.0.0.1", port=args.port, log_level="warning")
    else:
        from .bad_inputs import demonstrate

        return 0 if demonstrate(args.data, args.key_file) else 1
    return 0


def _start_logging(verbose: bool) -> None:
    handler = logging.StreamHandler()  # to stderr, so that the results on stdout stay clean
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    logger = logging.getLogger("clinical")
    logger.handlers = [handler]
    logger.setLevel(logging.INFO if verbose else logging.WARNING)


def _fail(message: str, code: int = 1) -> int:
    print(message, file=sys.stderr)
    return code


def _print_summary(summary: dict[str, Any]) -> None:
    print(f"\n{'FILE':<14}{'ROWS IN':>11}{'KEPT':>11}{'REJECTED':>11}")
    for name, n in summary["files"].items():
        print(f"{name:<14}{n['in']:>11,}{n['kept']:>11,}{n['rejected']:>11,}")
    print(f"\n{'RULE':<28}{'FILE':<14}{'ACTION':<10}{'ROWS':>10}  WHY")
    for file, rule, action, rows, why in summary["rules"]:
        print(f"{rule:<28}{file:<14}{action:<10}{rows:>10,}  {why}")
    print(f"\nPrivacy check passed: {summary['text_values_checked']:,} different text values, no raw identifier found.")


def _print_answer(database: Path, question_file: Path) -> None:
    wording, question = read_question(question_file)
    with open_dataset(database) as con:
        result = ask(con, question, Gate())
    print(f"\n{wording}")
    for step in result.get("steps", []):
        print(f"  {step.get('count', 'hidden'):>7}  {step['filter']}")
    print(f"ANSWER: {result['count']} patients" if result["status"] == "answered" else f"REFUSED: {result['reason']}")
