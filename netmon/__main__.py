import argparse
import logging

from . import config as config_module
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
    serve(config, db, monitor)


if __name__ == "__main__":
    main()
