"""Entry point: python3 -m solo_runner."""

import sys

from . import handover
from .config import ConfigError, load
from .dispatcher import Dispatcher
from .log import log, setup
from .metrics import serve


def main() -> int:
    handover.hand_over()
    handover.protect_memory()
    handover.take_over()
    try:
        config = load()
    except ConfigError as err:
        print(f"solo-runner: {err}", file=sys.stderr)
        return 2
    setup(config.log_format, config.webui_log_lines if config.webui_port else 0)
    if config.mode == "scaleset":
        from .scaleset_mode import ScaleSetDispatcher

        dispatcher = ScaleSetDispatcher(config)
    else:
        dispatcher = Dispatcher(config)
    if config.metrics_port:
        try:
            serve(dispatcher.metrics, config.metrics_addr, config.metrics_port)
        except OSError as err:
            print(f"solo-runner: metrics on {config.metrics_addr}:{config.metrics_port}: {err}", file=sys.stderr)
            return 2
        log(f"metrics on http://{config.metrics_addr}:{config.metrics_port}/metrics")
    if config.webui_port:
        from .webui import serve as serve_webui

        try:
            serve_webui(dispatcher, config.webui_addr, config.webui_port)
        except OSError as err:
            print(f"solo-runner: web UI on {config.webui_addr}:{config.webui_port}: {err}", file=sys.stderr)
            return 2
        log(f"web UI on http://{config.webui_addr}:{config.webui_port}/ (no login: see README, Security)")
    try:
        dispatcher.run()
    except KeyboardInterrupt:  # pragma: no cover - signal handler normally catches it
        log("interrupted")
    return 0


if __name__ == "__main__":
    sys.exit(main())
