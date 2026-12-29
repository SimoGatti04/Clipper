PYTHON ?= .venv/bin/python

.PHONY: test compile check

test:
	cd cli && ../$(PYTHON) -B -m unittest discover -s tests

compile:
	$(PYTHON) -B -m py_compile cli/clipper.py cli/core/*.py cli/modules/*.py cli/tools/*.py

check: compile test
	git diff --check
