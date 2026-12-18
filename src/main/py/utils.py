#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import configparser
import datetime
import os
import time


def epoch_now():
    # return calendar.timegm(time.gmtime())
    return int(time.time())


def iso_timestamp_now():  # example: 2020-05-03T15:49:48
    return iso_timestamp(epoch_now())


def iso_timestamp(epoch):
    return datetime.datetime.utcfromtimestamp(epoch).isoformat(sep='Z')


def iso_timestamp4files():
    return iso_timestamp_now().replace(':', '-')


def local_timestamp_now():  # example: 2020-05-03T15:49:48
    return local_timestamp(epoch_now())


def local_timestamp(epoch):
    if time.localtime().tm_isdst and time.daylight:
        separator = 'S'  # Summer time
    else:
        separator = 'W'  # Winter time
    return datetime.datetime.fromtimestamp(epoch).isoformat(sep=separator)


def get_home():
    # if failing here, test "from pathlib import Path / home = str(Path.home())"
    return os.path.expanduser("~")


def get_repository():
    """The folder of this repository, whatever its name (e.g. ~/susanoo_WeatherStation, git clone's default): the
    collector keeps its files in it (captures/, failed_request.sql, conflicting_measures.tsv)."""
    # This file is src/main/py/utils.py of the repository: 4 levels up, links resolved
    return os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.realpath(__file__)))))


def get_config():
    config = configparser.ConfigParser()
    # UTF-8 whatever the locale of the server (e.g. a Title with accents)
    config.read(get_home() + '/.config/susanoo_WeatherStation.conf', encoding="utf-8")
    return config
