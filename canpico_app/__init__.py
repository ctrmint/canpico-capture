"""The CANPico desktop app (CAP-11, ADR 0003): GTK 4 and libadwaita over the core in canpico/.

- app: the application, its shortcuts, the style, the icon, and offline on a signal.
- window: the header (the board's state, Stop, the bench switch), the pages, the status line.
- connect_page, watch_page, record_page, replay_page, create_page, simulate_page, flood_page,
  scenarios_page, compare_page, endtoend_page: the pages, Alt+1 to Alt+0.
- columns: the pages' two columns; graph: the Watch page's graph.
- desktop: `make install-app` and `make uninstall-app` (no GTK needed).
- icons: the app's icons, as installed (hicolor).
"""
