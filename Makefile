.PHONY: venv test

# A local Python for the launchers, with pyserial (and pytest for the tests). It sees the
# system's packages, so the app finds GTK 4, libadwaita and PyGObject (ADR 0003).
venv:
	python3 -m venv --system-site-packages .venv
	.venv/bin/pip install -e '.[dev]'

test:
	python3 -m pytest -q
