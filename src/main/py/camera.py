#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
Pictures of a Raspberry Pi camera with rpicam-still, where the picamera library is gone (Raspberry Pi OS Bookworm and
later, the 64-bit systems: the camera through libcamera; 'libcamera-still' is the command's former name, Bullseye).
The settings of the camera's [CAMERA:<name>] section of the config keep picamera's names and ranges (those of the
older stations), converted here:
    resolution = 2592x1944      --width 2592 --height 1944
    brightness = 46             0 to 100, 50 by default     --brightness -0.08 (-1 to 1, 0 by default)
    contrast = 10               -100 to 100, 0 by default   --contrast 1.10 (0 to 2 here, 1 by default)
    awb_mode = sunlight         --awb daylight
    awb_gains_red = 1.5 and awb_gains_blue = 1.2    --awbgains 1.5,1.2 (fixed gains: no automatic white balance)
"""

import logging
import pathlib
import shutil
import subprocess
import time

import utils

log = logging.getLogger("camera.py")

COMMANDS = ("rpicam-still", "libcamera-still")
# picamera's white balance modes and rpicam-still's
AWB_MODES = {"auto": "auto", "sunlight": "daylight", "cloudy": "cloudy", "shade": "cloudy", "tungsten": "tungsten",
             "fluorescent": "fluorescent", "incandescent": "incandescent"}
# Time to set the exposure and the white balance before the picture (ms), as the 5 s of preview of picamera
SETTLE_MS = 5000
ATTEMPTS = 3  # the camera may be busy, e.g. with another picture: within the collector's minute
TIMEOUT_SECONDS = 20


def still_command():
    """The command taking pictures, None without one."""
    for command in COMMANDS:
        path = shutil.which(command)
        if path:
            return path
    return None


def still_options(section):
    """rpicam-still's options from the camera's section of the config (picamera's names and ranges)."""
    options = []
    resolution = section.get("resolution", fallback=None)
    if resolution:
        try:
            width, height = (int(part) for part in resolution.lower().split("x"))
            options += ["--width", str(width), "--height", str(height)]
        except ValueError:
            log.error("Camera resolution %r not understood (e.g. 2592x1944): the camera's own", resolution)
    brightness = section.getint("brightness", fallback=None)
    if brightness is not None:
        options += ["--brightness", "%.2f" % ((brightness - 50) / 50.0)]
    contrast = section.getint("contrast", fallback=None)
    if contrast is not None:
        options += ["--contrast", "%.2f" % (1 + contrast / 100.0)]
    red = section.getfloat("awb_gains_red", fallback=None)
    blue = section.getfloat("awb_gains_blue", fallback=None)
    awb_mode = section.get("awb_mode", fallback=None)
    if red and blue:
        options += ["--awbgains", "%g,%g" % (red, blue)]
    elif red or blue:
        log.warning("Camera: awb_gains_red and awb_gains_blue go together, one alone is ignored")
    if awb_mode and not (red and blue):
        if awb_mode not in AWB_MODES:
            log.warning("Camera white balance %r unknown here: auto (known: %s)", awb_mode, ", ".join(AWB_MODES))
        options += ["--awb", AWB_MODES.get(awb_mode, "auto")]
    return options


def take_picture(camera_name, config, captures_folder):
    """Takes a picture into captures/<camera>/<year>/<MM-DD>/<camera>_<time>.jpg; returns its path in captures/,
    None when it failed (an ERROR logged)."""
    command = still_command()
    if command is None:
        log.error("No camera command (rpicam-still) nor picamera library: no picture. On Raspberry Pi OS, install "
                  "the package rpicam-apps-lite (sudo apt install rpicam-apps-lite)")
        return None
    section_name = "CAMERA:" + camera_name
    if not config.has_section(section_name):
        config.add_section(section_name)  # the camera's defaults
    options = still_options(config[section_name])
    for attempt in range(1, ATTEMPTS + 1):
        now = utils.iso_timestamp4files()
        folder = camera_name + "/" + now[0:4] + "/" + now[5:10]
        pathlib.Path(captures_folder, folder).mkdir(mode=0o755, parents=True, exist_ok=True)
        path = folder + "/" + camera_name + "_" + now + ".jpg"
        full_command = [command, "--nopreview", "--timeout", str(SETTLE_MS), "--output",
                        str(pathlib.Path(captures_folder, path))] + options
        log.debug("Picture: %s", " ".join(full_command))
        try:
            result = subprocess.run(full_command, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                    universal_newlines=True, timeout=TIMEOUT_SECONDS)
            if result.returncode == 0 and pathlib.Path(captures_folder, path).is_file():
                return path
            error = (result.stderr or result.stdout).strip().splitlines()[-1:] or ["exit code %d" % result.returncode]
        except subprocess.TimeoutExpired:
            error = ["no picture after %d s" % TIMEOUT_SECONDS]
        log.warning("Picture failed (attempt %d of %d): %s", attempt, ATTEMPTS, error[0])
        if attempt < ATTEMPTS:
            time.sleep(attempt)
    log.error("No picture of the camera '%s' after %d attempts: see the warnings above", camera_name, ATTEMPTS)
    return None
