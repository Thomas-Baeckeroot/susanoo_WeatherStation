"""Tests of camera.py (pictures with rpicam-still, where picamera is gone) and of the sensors read without a library
(sensors_functions.py: the processor's temperature, the I2C bus given), with a stand-in of rpicam-still recording its
arguments and fake modules (no camera nor sensor needed).

Run from the repository root:
    /usr/local/share/susanoo-py-venv/bin/python3 -m unittest discover -s src/test/py -p test_camera.py -v
"""
import configparser
import os
import shutil
import sys
import tempfile
import types
import unittest
import unittest.mock

SOURCES = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "main", "py"))
sys.path.insert(0, SOURCES)

import camera  # noqa: E402

# Writes its arguments to $ARGS, then a picture where --output says, unless $FAIL says how many runs fail first
STILL = """#!/bin/sh
echo "$@" >> "$ARGS"
runs=$(cat "$ARGS" | wc -l)
if [ "$runs" -le "${FAIL:-0}" ]; then
    echo "ERROR: *** failed to acquire camera /base/soc/i2c0mux/i2c@1/imx219@10 ***" >&2
    exit 1
fi
while [ "$#" -gt 0 ]; do
    [ "$1" = "--output" ] && echo jpg > "$2"
    shift
done
"""


def section(text):
    config = configparser.ConfigParser()
    config.read_string("[CAMERA:cam]\n" + text)
    return config


class CameraTest(unittest.TestCase):

    def setUp(self):
        self.folder = tempfile.mkdtemp(prefix="camera-test-")
        self.tools = os.path.join(self.folder, "tools")
        os.makedirs(self.tools)
        self.captures = os.path.join(self.folder, "captures")
        self.args = os.path.join(self.folder, "args")
        self.environ = unittest.mock.patch.dict(os.environ, {"ARGS": self.args})
        self.environ.start()
        self.sleep = unittest.mock.patch.object(camera.time, "sleep")
        self.sleep.start()
        self.clock = unittest.mock.patch.object(camera.utils, "iso_timestamp4files",
                                                return_value="2026-12-24Z09-30-09")
        self.clock.start()

    def tearDown(self):
        self.clock.stop()
        self.sleep.stop()
        self.environ.stop()
        shutil.rmtree(self.folder, ignore_errors=True)

    def install(self, name="rpicam-still"):
        with open(os.path.join(self.tools, name), "w") as out:
            out.write(STILL)
        os.chmod(os.path.join(self.tools, name), 0o755)

    def take(self, config, **environ):
        with unittest.mock.patch.dict(os.environ, dict(environ, PATH=self.tools + os.pathsep + "/usr/bin:/bin")):
            with self.assertLogs("camera.py", "DEBUG") as logs:
                path = camera.take_picture("cam", config, self.captures)
        return path, logs.output

    def calls(self):
        with open(self.args) as source:
            return [line.split() for line in source]

    def test_picture_with_the_settings_of_picamera(self):
        self.install()
        path, _ = self.take(section("resolution = 2592x1944\nbrightness = 46\ncontrast = 10\nawb_mode = sunlight\n"))
        self.assertEqual("cam/2026/12-24/cam_2026-12-24Z09-30-09.jpg", path)
        self.assertTrue(os.path.isfile(os.path.join(self.captures, path)))
        self.assertEqual([["--nopreview", "--timeout", "5000", "--output", os.path.join(self.captures, path),
                           "--width", "2592", "--height", "1944", "--brightness", "-0.08", "--contrast", "1.10",
                           "--awb", "daylight"]], self.calls())

    def test_fixed_white_balance(self):
        self.assertEqual(["--awbgains", "1.5,1.2"],
                         camera.still_options(section("awb_mode = off\nawb_gains_red = 1.5\nawb_gains_blue = 1.2\n")
                                              ["CAMERA:cam"]))
        with self.assertLogs("camera.py", "WARNING") as logs:
            self.assertEqual(["--awb", "auto"],
                             camera.still_options(section("awb_mode = horizon\nawb_gains_red = 1.5\n")["CAMERA:cam"]))
        self.assertIn("one alone is ignored", logs.output[0])
        self.assertIn("'horizon' unknown here: auto", logs.output[1])

    def test_camera_without_settings(self):
        self.install()
        config = configparser.ConfigParser()  # no [CAMERA:cam] section: the camera's defaults
        path, _ = self.take(config)
        self.assertEqual([["--nopreview", "--timeout", "5000", "--output", os.path.join(self.captures, path)]],
                         self.calls())

    def test_former_name_of_the_command(self):
        self.install("libcamera-still")  # Raspberry Pi OS Bullseye
        path, _ = self.take(section(""))
        self.assertEqual("cam/2026/12-24/cam_2026-12-24Z09-30-09.jpg", path)

    def test_busy_camera_tried_again(self):
        self.install()
        path, logs = self.take(section(""), FAIL="2")
        self.assertEqual("cam/2026/12-24/cam_2026-12-24Z09-30-09.jpg", path)
        self.assertEqual(3, len(self.calls()))
        self.assertIn("Picture failed (attempt 1 of 3): ERROR: *** failed to acquire camera", "\n".join(logs))

    def test_no_picture(self):
        self.install()
        path, logs = self.take(section(""), FAIL="9")
        self.assertIsNone(path)
        self.assertIn("ERROR:camera.py:No picture of the camera 'cam' after 3 attempts", "\n".join(logs))

    def test_no_camera_command(self):
        path, logs = self.take(section(""))
        self.assertIsNone(path)
        self.assertIn("sudo apt install rpicam-apps-lite", "\n".join(logs))

    def test_resolution_not_understood(self):
        with self.assertLogs("camera.py", "ERROR"):
            self.assertEqual([], camera.still_options(section("resolution = large\n")["CAMERA:cam"]))


class SensorsTest(unittest.TestCase):
    """sensors_functions.py: no gpiozero needed; the I2C bus given to the BMP085 and the TSL2561."""

    def setUp(self):
        self.folder = tempfile.mkdtemp(prefix="sensors-test-")
        self.environ = unittest.mock.patch.dict(os.environ, {"HOME": self.folder})  # its log
        self.environ.start()
        self.modules = unittest.mock.patch.dict(sys.modules)
        self.modules.start()
        sys.modules.pop("sensors_functions", None)
        import sensors_functions
        self.sensors = sensors_functions

    def tearDown(self):
        self.modules.stop()
        self.environ.stop()
        shutil.rmtree(self.folder, ignore_errors=True)

    def test_processor_temperature(self):
        thermal = os.path.join(self.folder, "temp")
        with open(thermal, "w") as out:
            out.write("47615\n")
        with unittest.mock.patch.object(self.sensors, "THERMAL_ZONE", thermal):
            self.assertEqual(47.615, self.sensors.value_cpu_temp())

    def test_i2c_bus_given(self):
        buses = []

        class Device:
            def __init__(self, **kwargs):
                buses.append(kwargs.get("busnum"))

            def read_temperature(self):
                return 7.5

            def read_sealevel_pressure(self, altitude):
                return 101325.0

            def lux(self):
                return 1200

        bmp = types.ModuleType("Adafruit_BMP")
        bmp.BMP085 = types.ModuleType("Adafruit_BMP.BMP085")
        bmp.BMP085.BMP085 = Device
        sys.modules.update({"Adafruit_BMP": bmp, "Adafruit_BMP.BMP085": bmp.BMP085,
                            "tsl2561": types.SimpleNamespace(TSL2561=Device)})
        self.assertEqual(7.5, self.sensors.value_ext_temperature())
        self.assertEqual(1013.25, self.sensors.value_sealevelpressure())
        self.assertEqual(1200, self.sensors.value_luminosity())
        self.assertEqual([1, 1, 1], buses)

    def test_picture_without_picamera(self):
        sys.modules["picamera"] = None  # import fails: Raspberry Pi OS Bookworm and later
        with unittest.mock.patch.object(self.sensors.rpicam, "take_picture", return_value="cam/x.jpg") as take:
            self.assertEqual("cam/x.jpg", self.sensors.take_picture("cam"))
        self.assertEqual("cam", take.call_args[0][0])
        self.assertEqual(self.sensors.METEO_FOLDER + "/captures", take.call_args[0][2])


if __name__ == "__main__":
    unittest.main()
