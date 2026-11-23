"""Compatibility entry for verified open-source packaging.

Historical internal scale results are not reused as evidence for a new public
binary. See release-verification.json in the portable ZIP.
"""
from package_windows_release import main

if __name__ == '__main__':
    main()
