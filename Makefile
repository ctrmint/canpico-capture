.PHONY: venv test

# A local Python for the `capture` launcher, with pyserial (and pytest for the tests).
venv:
	python3 -m venv .venv
	.venv/bin/pip install -e '.[dev]'

test:
	python3 -m pytest -q
