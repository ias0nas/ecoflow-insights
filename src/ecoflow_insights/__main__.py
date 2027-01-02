import sys


def main():
    if sys.argv[1:] == ["update"]:  # before anything else is loaded, because an update has to be able to repair that
        from .update import run

        sys.exit(run())
    from .cli import main as others

    others()


if __name__ == "__main__":
    main()
