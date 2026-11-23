Offline release assets are provisioned by scripts, never downloaded at application runtime.
Expected: libreoffice/, fonts/, ner/; RapidOCR model assets are packaged from its pinned wheel.
Run provision scripts then build_release.py to create a manifest with file hashes and licenses.
