import multiprocessing
import sys

if __name__ == '__main__':
    multiprocessing.freeze_support()
    if len(sys.argv)==3 and sys.argv[1]=='--self-test':
        from local_redactor.selftest import run
        sys.exit(run(sys.argv[2]))
    elif len(sys.argv)==3 and sys.argv[1]=='--has-self-test':
        from local_redactor.has import self_test
        sys.exit(self_test(sys.argv[2]))
    elif len(sys.argv)==3 and sys.argv[1]=='--gui-smoke-test':
        from local_redactor.selftest import gui_smoke
        sys.exit(gui_smoke(sys.argv[2]))
    else:
        from local_redactor.ui import run
        sys.exit(run())
