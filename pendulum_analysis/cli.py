"""Choose the reviewed report for audited runs, or analyze raw timing inputs."""
import argparse
from pathlib import Path
import sys


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] == 'dual-pps':
        from .dual_pps.__main__ import main as dual_pps_main
        return dual_pps_main(argv[1:])
    probe = argparse.ArgumentParser(add_help=False, allow_abbrev=False)
    probe.add_argument("input", type=Path, nargs="?")
    probe.add_argument("--out")
    probe.add_argument("--format", choices=("html", "pdf"))
    probe.add_argument("--timing-reference")
    probe.add_argument("--serve", action="store_true")
    probe.add_argument("--open-browser", action="store_true")
    args, _ = probe.parse_known_args(argv)
    if args.format == "pdf" or (args.input is not None and (args.input / "selection-audit.json").is_file()):
        from .review.entry import main as review_main
        return review_main(argv)
    from .suite.__main__ import main as suite_main
    return suite_main(argv)

if __name__ == "__main__":
    raise SystemExit(main())
