import multiprocessing


def main():
    multiprocessing.freeze_support()
    from .ui import run
    return run()


if __name__ == '__main__':
    raise SystemExit(main())
