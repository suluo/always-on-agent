PYTHON ?= python3

.PHONY: demo demo-all ambient burst digest async chaos serve test status connect doctor watch clean

demo:
	$(PYTHON) -m alwayson demo incident

demo-all:
	$(PYTHON) -m alwayson demo all

ambient:
	$(PYTHON) -m alwayson demo ambient

burst:
	$(PYTHON) -m alwayson demo burst

digest:
	$(PYTHON) -m alwayson demo digest

async:
	$(PYTHON) -m alwayson demo async

chaos:
	$(PYTHON) -m alwayson demo chaos

serve:
	$(PYTHON) -m alwayson serve --demo

test:
	$(PYTHON) -m unittest discover -s tests -v

connect:
	$(PYTHON) -m alwayson connect --from-dsh

doctor:
	$(PYTHON) -m alwayson doctor

watch:
	$(PYTHON) -m alwayson watch --demo

status:
	$(PYTHON) -m alwayson status

clean:
	rm -rf .alwayson __pycache__ alwayson/__pycache__ alwayson/demo/__pycache__ tests/__pycache__
