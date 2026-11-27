import argparse
import logging
import signal
import sys

if sys.version_info < (3, 11):
    sys.exit(f"netmon needs Python 3.11 or newer (tomllib); this is {sys.version.split()[0]} at {sys.executable}")

from . import config as config_module
from .clients import PiholeClients
from .db import Database
from .monitor import Monitor
from .web import serve


def main():
    parser = argparse.ArgumentParser(prog="netmon", description="Home internet health monitor")
    parser.add_argument("-c", "--config", default="config.toml")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    config = config_module.load(args.config)
    db = Database(config["monitor"]["db_path"])
    monitor = Monitor(config, db)
    monitor.start()

    def shutdown(*_):
        monitor.stop.set()
        monitor.flush()
        sys.exit(0)

    signal.signal(signal.SIGTERM, shutdown)
    signal.signal(signal.SIGINT, shutdown)
    serve(config, db, monitor, PiholeClients(config["pihole"]))


if __name__ == "__main__":
    main()
