.PHONY: venv test install-app uninstall-app

# A local Python for the launchers, with pyserial (and pytest for the tests). It sees the
# system's packages, so the app finds GTK 4, libadwaita and PyGObject (ADR 0003).
venv:
	python3 -m venv --system-site-packages .venv
	.venv/bin/pip install -e '.[dev]'

test:
	python3 -m pytest -q

# The app in GNOME's app grid, still run from this clone (#40): a .desktop file and the icons in
# ~/.local/share. Only Python's standard library is needed.
install-app:
	python3 -m canpico_app.desktop install

uninstall-app:
	python3 -m canpico_app.desktop uninstall
