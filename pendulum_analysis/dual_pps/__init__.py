"""Repeatable offline diagnostics for the same PPS on two capture inputs."""


def run_analysis(*args, **kwargs):
    """Freeze input prefixes and write a dual-PPS report; see pipeline API."""
    from .pipeline import run_analysis as run
    return run(*args, **kwargs)


__all__ = ['run_analysis']
