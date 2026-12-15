"""TokenSaver: an LLM cost-optimisation gateway."""


def main() -> None:
    """Entry point of the `tokensaver` command (see tokensaver.cli)."""
    from tokensaver.cli import main as cli_main

    cli_main()
