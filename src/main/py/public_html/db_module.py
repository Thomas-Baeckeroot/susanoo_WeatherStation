#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import configparser
import os

# import psycopg2 as db_module  # PostgreSQL library
# import mariadb as db_module  # MariaDB library
# import mysql.connector as db_module  # MySQL library
import pymysql as db_module  # PyMySQL - If failing here, try: `sudo python3 -m pip install PyMySQL` or check/rerun install.sh (repository's root)
import time


# from .. import utils  # FIXME Not working because files here are linked (ln) in home of 'web' user!


def epoch_now():
    # Function copied from utils.py
    # return calendar.timegm(time.gmtime())
    return int(time.time())


def get_home():
    # Function copied from utils.py
    # if failing here, test "from pathlib import Path / home = str(Path.home())"
    return os.path.expanduser("~")


def get_config():
    # Function copied from utils.py
    config = configparser.ConfigParser()
    # UTF-8 whatever the locale of the server (e.g. a Title with accents)
    config.read(get_home() + '/.config/susanoo_WeatherStation.conf', encoding="utf-8")
    return config


# Every connection reads the values committed by now, at each statement (READ COMMITTED). Under REPEATABLE READ (the
# default), a measure that another session stored after a transaction's first read stays unseen by its plain reads, and
# MariaDB 11.6 and later (innodb_snapshot_isolation; Debian 13's 11.8) refuse its insert, rolling back the whole
# transaction (error 1020) instead of skipping it (measures_store.store()); a long read (an export) would also keep its
# snapshot, and its old rows, until its end.
SESSION_SETUP = "SET SESSION TRANSACTION ISOLATION LEVEL READ COMMITTED"


def get_conn(host=None):
    config = get_config()

    if host is None:
        database = config.get('DATABASE', 'Name', fallback='weather_station')
        user = config.get('DATABASE', 'User')  # Could have default fallback to os.getusername()
        password = config.get('DATABASE', 'Password')
        port = config.getint('DATABASE', 'Port', fallback=3306)
        conn = db_module.Connect(
            database=database,
            user=user,
            password=password,
            port=port,
            init_command=SESSION_SETUP)
    else:
        database = config.get('remote:' + host, 'Name', fallback='weather_station')
        user = config.get('remote:' + host, 'User')  # Could have default fallback to os.getusername()
        password = config.get('remote:' + host, 'Password')
        port = config.getint('remote:' + host, 'Port', fallback=3306)
        # Remote Pis may be unreachable (WiFi loss) or busy: fail instead of hanging the collector
        conn = db_module.Connect(
            host=host,
            database=database,
            user=user,
            password=password,
            port=port,
            connect_timeout=10,
            read_timeout=300,  # above max_statement_time of copy_values_from_server()
            write_timeout=120,
            init_command=SESSION_SETUP)

    return conn
