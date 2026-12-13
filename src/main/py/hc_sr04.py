#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Distance measured by an HC-SR04 ultrasonic sensor (e.g. the level of the rainwater tank of grangette: the sensor on
the lid, looking down, about 94 cm from the bottom and 15 cm from the overflow).

Each ping: the trigger pulsed, then the echo pulse timed, its length being the round trip of the sound. What the
measurements of grangette showed (2026-12-13, the empty tank as target):
- a single ping varies by about +-1 to 2.5 cm, the same when its edges are timed to the microsecond (pigpio): the noise
  is the sensor's, not Python's; consecutive pings are independent: a measurement is the mean of many pings;
- the pins must stay configured during the whole measurement: released between readings (GPIO.cleanup()), the trigger
  floats and the sensor fires by itself, so that a next ping started in the middle of an echo (the library used
  before, Bluetin_Echo, then returned the uptime of the Pi as the echo's length: 41 % of its readings, a minute in 10
  without value);
- under a heavy load, Python may be interrupted while timing an edge: each edge is known within the time between two
  readings of the pin, a ping whose edges are not known within EDGE_GAP_SECONDS is dropped;
- stray echoes: about 1 ping in 8 is more than CLOSE_CM shorter than the median of its measurement (on grangette,
  around 91 cm), 1 in 80 longer.
A measurement takes PINGS valid pings (about 1.6 s), at most MAX_ATTEMPTS, and returns the mean of those within
CLOSE_CM of their median (the stray echoes left out). None, an error, when fewer than MIN_PINGS are valid or that close
(two groups of echoes, pings too scattered). No daemon nor library beyond RPi.GPIO.

Kept compatible with Python 3.7 (system python3 of the Raspberry Pis).
"""

import contextlib
import fcntl
import logging
import os
import statistics
import sys
import time

import utils

log = logging.getLogger("hc_sr04")

# BCM numbers of the pins (grangette; see README.md)
TRIGGER_PIN = 19
ECHO_PIN = 13
PINGS = 20  # valid pings of a measurement: +-0.27 cm from one measurement to the next (grangette's collector)
# Fewer valid pings (a heavy load: Python misses whole echoes) or fewer within CLOSE_CM of their median (two groups of
# echoes, pings too scattered): no measurement. The mean of 5 pings: +-0.6 cm (10: +-0.4 cm)
MIN_PINGS = 5
MAX_ATTEMPTS = 100  # under a heavy load, many pings are dropped
PING_INTERVAL_SECONDS = 0.065  # the sensor needs 60 ms between pings
ECHO_LOW_WAIT_SECONDS = 0.3  # a previous echo still high: waited for, up to this
RISE_TIMEOUT_SECONDS = 0.03  # grangette's sensor raises its echo about 9 ms after the trigger
FALL_TIMEOUT_SECONDS = 0.03  # beyond 5 m
# An edge known less precisely (Python interrupted): ping dropped. Reading the pin twice takes about 6 us on a Pi 4,
# 10 us on a Pi 3 B+, 30 us on a Pi Zero; within 100 us, an edge is known within +-0.85 cm, less than the sensor's own
# noise (about +-1 cm per ping)
EDGE_GAP_SECONDS = 100e-6
CLOSE_CM = 1.5
MAX_DISTANCE_CM = 400  # beyond, the sensor's readings are not reliable
LOCK_FILE = os.path.join(utils.get_home(), ".susanoo-sync-locks", "hc_sr04.lock")


def speed_of_sound(temp_celsius):
    """In m/s, in air at `temp_celsius`."""
    return 331.5 + 0.6 * temp_celsius


def read_pin(gpio, clock):
    """(level of the echo pin, time before reading it, time after): the level was the pin's somewhere in between."""
    before = clock()
    level = gpio.input(ECHO_PIN)
    return level, before, clock()


def ping(gpio, clock):
    """One ping: (None, echo length in seconds) or (reason it was dropped, None).

    An edge of the echo happened after the last reading of the pin's former level began and before the first reading
    of its new level ended: that interval is its uncertainty. Python interrupted between those (even between reading
    the pin and the clock) makes it long: the ping is then dropped, not given a wrong length."""
    start = clock()
    while gpio.input(ECHO_PIN):  # the echo of a previous ping (or of a ping the sensor fired by itself)
        if clock() - start > ECHO_LOW_WAIT_SECONDS:
            return "echo stuck high", None
    gpio.output(TRIGGER_PIN, gpio.HIGH)
    time.sleep(0.00001)
    gpio.output(TRIGGER_PIN, gpio.LOW)
    triggered = clock()
    last_low = None  # time the last reading of a low level began
    while True:
        high, before, after = read_pin(gpio, clock)
        if high:
            break
        last_low = before
        if after - triggered > RISE_TIMEOUT_SECONDS:
            return "no echo", None
    if last_low is None:
        return "echo already high", None  # started before this ping: its length unknown
    rise, rise_uncertainty = (last_low + after) / 2, after - last_low
    last_high = before  # the reading that saw the echo high
    while True:
        high, before, after = read_pin(gpio, clock)
        if not high:
            break
        last_high = before
        if after - rise > FALL_TIMEOUT_SECONDS:
            return "echo too long", None
    fall, fall_uncertainty = (last_high + after) / 2, after - last_high
    if max(rise_uncertainty, fall_uncertainty) > EDGE_GAP_SECONDS:
        return "imprecise timing", None
    return None, fall - rise


def summarise(distances):
    """(the mean of the distances within CLOSE_CM of their median, their number): (None, 0) when there is none, e.g. two
    groups of echoes, their median between them."""
    median = statistics.median(distances)
    close = [d for d in distances if abs(d - median) <= CLOSE_CM]
    return (sum(close) / len(close) if close else None), len(close)


@contextlib.contextmanager
def sensor_lock(path):
    """Yields True if this process may use the sensor: two runs of the collector never ping it at the same time."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as lock_file:
        try:
            fcntl.flock(lock_file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
            return
        yield True


def measure_distance(temp_celsius=15, gpio=None, clock=time.monotonic, sleep=time.sleep, lock_file=None):
    """The distance in cm (temp_celsius: the air's, for the speed of sound), None when it could not be measured."""
    with sensor_lock(lock_file or LOCK_FILE) as allowed:
        if not allowed:
            log.warning("HC-SR04: another run is measuring, skipped")
            return None
        if gpio is None:
            import RPi.GPIO as gpio
        gpio.setwarnings(False)
        gpio.setmode(gpio.BCM)
        # Configured for the whole measurement and left so: a floating trigger makes the sensor fire by itself
        gpio.setup(TRIGGER_PIN, gpio.OUT, initial=gpio.LOW)
        gpio.setup(ECHO_PIN, gpio.IN)
        cm_per_second = speed_of_sound(temp_celsius) * 100 / 2
        distances, dropped = [], {}
        attempts = 0
        while len(distances) < PINGS and attempts < MAX_ATTEMPTS:
            attempts += 1
            reason, seconds = ping(gpio, clock)
            if reason is None and not 0 < seconds * cm_per_second <= MAX_DISTANCE_CM:
                reason = "out of range"
            if reason is None:
                distances.append(seconds * cm_per_second)
            else:
                dropped[reason] = dropped.get(reason, 0) + 1
            sleep(PING_INTERVAL_SECONDS)
        details = "{0} valid of {1} pings, dropped: {2}".format(
            len(distances), attempts, ", ".join("{0} {1}".format(n, reason) for reason, n in sorted(dropped.items()))
            or "none")
        log.debug("HC-SR04 pings (cm): {0}".format(" ".join("{0:.1f}".format(d) for d in distances)))
        if len(distances) < MIN_PINGS:
            log.error("HC-SR04: no distance ({0})".format(details))
            return None
        distance, used = summarise(distances)
        ordered = sorted(distances)
        spread = "p10-p90 {0:.1f} cm".format(ordered[len(ordered) * 9 // 10] - ordered[len(ordered) // 10])
        if used < MIN_PINGS:  # the level is not known: a mean of so few pings would be stored as any other value
            log.error("HC-SR04: no distance, {0} pings within {1} cm of their median, at least {2} needed ({3}; {4})"
                      .format(used, CLOSE_CM, MIN_PINGS, details, spread))
            return None
        log.info("HC-SR04: {0:.2f} cm, mean of {1} pings close to their median ({2}; {3})".format(
            distance, used, details, spread))
        return distance


if __name__ == "__main__":  # a manual measurement: python3 hc_sr04.py [temperature in °C]
    logging.basicConfig(level=logging.DEBUG, format="%(asctime)s %(levelname)s %(message)s")
    print(measure_distance(float(sys.argv[1]) if len(sys.argv) > 1 else 15))
