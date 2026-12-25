"""Run the desktop app, or use the command line when options are provided."""

import sys


def main() -> None:
    args = sys.argv[1:]
    desktop_drop = getattr(sys, "frozen", False) and not any(arg.startswith("-") for arg in args)
    if args and not desktop_drop:
        from .cli import main as cli_main
        sys.exit(cli_main())
    from .gui import main as gui_main
    gui_main(args)


if __name__ == "__main__":
    main()
