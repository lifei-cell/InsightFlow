"""Stable compatibility entrypoint for demo data generation."""

from insightflow_data.cli import main


if __name__ == "__main__":
    raise SystemExit(main(["generate", *__import__("sys").argv[1:]]))
