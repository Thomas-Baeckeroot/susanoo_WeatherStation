"""hc_sr04.py: the HC-SR04 distance sensor read through a fake GPIO module, its echo pin given by scripts on a fake clock
(no Raspberry Pi nor RPi.GPIO needed)."""
import fcntl
import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "main", "py"))
import hc_sr04  # noqa: E402

CM_PER_SECOND = hc_sr04.speed_of_sound(15) * 100 / 2  # 17025 cm/s at 15 °C
ECHO_93_CM = 93 / CM_PER_SECOND


class FakeGPIO:
    """RPi.GPIO for the sensor. `pings`: one script per trigger: ("echo", rise delay, echo length), ("none",) or
    ("echo", ..., ..., {"pause": seconds, "at": seconds after the rise[, "in": "clock"]}) for a process interrupted
    while the echo is high, before reading the pin (or after, before reading the clock); `busy_before`: seconds during which the echo is still high before the first ping (a previous echo, a ping the
    sensor fired by itself)."""
    BCM, OUT, IN, HIGH, LOW = "BCM", "OUT", "IN", 1, 0

    def __init__(self, pings, busy_before=0.0, read_seconds=2e-6):
        self.now = 1000.0
        self.pings = list(pings)
        self.pulse = (self.now, self.now + busy_before) if busy_before else None
        self.read_seconds = read_seconds  # the time of one reading of the pin by the loop
        self.pause = None
        self.setups = []
        self.triggers = 0

    def clock(self):
        if self.pause and self.pause[2] == "clock" and self.now >= self.pause[1]:
            self.now += self.pause[0]
            self.pause = None
        return self.now

    def sleep(self, seconds):
        self.now += seconds

    def setwarnings(self, flag):
        pass

    def setmode(self, mode):
        assert mode == self.BCM

    def setup(self, pin, mode, initial=None):
        self.setups.append((pin, mode, initial))

    def output(self, pin, value):
        assert pin == hc_sr04.TRIGGER_PIN
        if value == self.LOW:
            self.triggers += 1
            script = self.pings.pop(0) if self.pings else ("none",)
            if script[0] == "echo":
                rise = self.now + script[1]
                self.pulse = (rise, rise + script[2])
                self.pause = ((script[3]["pause"], rise + script[3]["at"], script[3].get("in", "pin"))
                              if len(script) > 3 else None)
            else:
                self.pulse = None

    def input(self, pin):
        assert pin == hc_sr04.ECHO_PIN
        self.now += self.read_seconds
        if self.pause and self.pause[2] == "pin" and self.now >= self.pause[1]:  # interrupted before this reading
            self.now += self.pause[0]
            self.pause = None
        return 1 if self.pulse and self.pulse[0] <= self.now < self.pulse[1] else 0


class HcSr04Test(unittest.TestCase):

    def setUp(self):
        self.folder = tempfile.mkdtemp(prefix="hc-sr04-test-")
        self.lock = os.path.join(self.folder, "locks", "hc_sr04.lock")

    def tearDown(self):
        shutil.rmtree(self.folder, ignore_errors=True)

    def measure(self, gpio, temp=15):
        with self.assertLogs("hc_sr04", level="DEBUG") as logs:
            distance = hc_sr04.measure_distance(temp, gpio, gpio.clock, gpio.sleep, self.lock)
        return distance, "\n".join(logs.output)

    def test_valid_pings(self):
        gpio = FakeGPIO([("echo", 0.009, ECHO_93_CM)] * 25)
        distance, logs = self.measure(gpio)
        self.assertAlmostEqual(93, distance, delta=0.05)  # the edges known within one reading of the pin (2 us)
        self.assertEqual(hc_sr04.PINGS, gpio.triggers)
        self.assertRegex(logs, r"HC-SR04: 9[23]\.\d\d cm, mean of 20 pings close to their median")
        self.assertIn("20 valid of 20 pings, dropped: none", logs)
        # The pins stay configured: released, the trigger would float and the sensor fire by itself
        self.assertEqual([(hc_sr04.TRIGGER_PIN, "OUT", 0), (hc_sr04.ECHO_PIN, "IN", None)], gpio.setups)

    def test_speed_of_sound_from_the_temperature(self):
        distance, _ = self.measure(FakeGPIO([("echo", 0.009, ECHO_93_CM)] * 20), temp=0)
        self.assertAlmostEqual(93 * 331.5 / 340.5, distance, delta=0.05)

    def test_stray_echoes_left_out_of_the_mean(self):
        lengths = [ECHO_93_CM] * 17 + [90.4 / CM_PER_SECOND] * 3
        distance, logs = self.measure(FakeGPIO([("echo", 0.009, length) for length in lengths]))
        self.assertAlmostEqual(93, distance, delta=0.05)
        self.assertIn("mean of 17 pings close to their median", logs)

    def test_two_groups_of_echoes_no_value(self):
        # 10 echoes at 93 cm, 10 at 97 cm: their median, 95, falls between the groups, no ping within 1.5 cm of it.
        # The level is not known: an error, no value (it used to divide by zero)
        lengths = [ECHO_93_CM] * 10 + [97 / CM_PER_SECOND] * 10
        distance, logs = self.measure(FakeGPIO([("echo", 0.009, length) for length in lengths]))
        self.assertIsNone(distance)
        self.assertIn("ERROR:hc_sr04:HC-SR04: no distance, 0 pings within 1.5 cm of their median, at least 5 needed"
                      " (20 valid of 20 pings, dropped: none; p10-p90 4.0 cm)", logs)

    def test_pings_too_scattered_no_value(self):
        # 20 pings spread 1.2 cm apart: only 2 within 1.5 cm of their median, their mean as imprecise as 2 pings.
        # An error, no value, as with fewer than MIN_PINGS valid pings
        lengths = [(84 + 1.2 * i) / CM_PER_SECOND for i in range(20)]
        distance, logs = self.measure(FakeGPIO([("echo", 0.009, length) for length in lengths]))
        self.assertIsNone(distance)
        self.assertIn("ERROR:hc_sr04:HC-SR04: no distance, 2 pings within 1.5 cm of their median, at least 5 needed",
                      logs)
        # 5 close pings are enough (15 stray echoes, more than 1.5 cm away on both sides)
        lengths = [ECHO_93_CM] * 5 + [(88 - i) / CM_PER_SECOND for i in range(8)] + [(98 + i) / CM_PER_SECOND
                                                                                  for i in range(7)]
        distance, logs = self.measure(FakeGPIO([("echo", 0.009, length) for length in lengths]))
        self.assertAlmostEqual(93, distance, delta=0.05)
        self.assertIn("mean of 5 pings close to their median", logs)

    def test_slow_board_pings_kept(self):
        # A Pi Zero reads the pin about 3 times slower than a Pi 3 B+ (20 us here): its edges, known within 40 us,
        # are as precise as the sensor itself, the pings kept
        gpio = FakeGPIO([("echo", 0.009, ECHO_93_CM)] * 20, read_seconds=20e-6)
        distance, logs = self.measure(gpio)
        self.assertAlmostEqual(93, distance, delta=0.4)
        self.assertIn("20 valid of 20 pings, dropped: none", logs)

    def test_dropped_pings_replaced(self):
        pings = [("none",), ("echo", 0.0, ECHO_93_CM),  # no echo; an echo already high when the ping starts
                 ("echo", 0.009, 0.05),  # too long
                 ("echo", 0.009, 0.025),  # 425 cm: beyond what the sensor measures reliably
                 ("echo", 0.009, ECHO_93_CM, {"pause": 0.0002, "at": ECHO_93_CM - 1e-6})]  # interrupted at the fall
        gpio = FakeGPIO(pings + [("echo", 0.009, ECHO_93_CM)] * 20)
        distance, logs = self.measure(gpio)
        self.assertAlmostEqual(93, distance, delta=0.05)
        self.assertEqual(25, gpio.triggers)
        self.assertIn("20 valid of 25 pings, dropped: 1 echo already high, 1 echo too long, 1 imprecise timing,"
                      " 1 no echo, 1 out of range", logs)

    def test_interrupted_while_the_echo_is_high_but_not_at_an_edge(self):
        # Both edges still known within one reading of the pin: the ping is right, kept
        gpio = FakeGPIO([("echo", 0.009, ECHO_93_CM, {"pause": 0.002, "at": ECHO_93_CM / 2})] * 20)
        distance, logs = self.measure(gpio)
        self.assertAlmostEqual(93, distance, delta=0.05)
        self.assertIn("dropped: none", logs)

    def test_interrupted_between_reading_the_pin_and_the_clock(self):
        # The pin read high just before the fall, the clock read 200 us later: the fall is only known within those
        # 200 us, the ping dropped (taking the late time would make the echo 3.4 cm too long)
        pings = [("echo", 0.009, ECHO_93_CM, {"pause": 0.0002, "at": ECHO_93_CM - 3e-6, "in": "clock"})]
        distance, logs = self.measure(FakeGPIO(pings + [("echo", 0.009, ECHO_93_CM)] * 20))
        self.assertAlmostEqual(93, distance, delta=0.05)
        self.assertIn("20 valid of 21 pings, dropped: 1 imprecise timing", logs)

    def test_echo_of_a_previous_ping_waited_for(self):
        gpio = FakeGPIO([("echo", 0.009, ECHO_93_CM)] * 20, busy_before=0.1)
        distance, logs = self.measure(gpio)
        self.assertAlmostEqual(93, distance, delta=0.05)
        self.assertIn("dropped: none", logs)
        stuck = FakeGPIO([("echo", 0.009, ECHO_93_CM)] * 25, busy_before=0.5)  # longer than ECHO_LOW_WAIT_SECONDS
        distance, logs = self.measure(stuck)
        self.assertIn("1 echo stuck high", logs)

    def test_no_measurement_is_an_error(self):
        gpio = FakeGPIO([("none",)] * 100)
        distance, logs = self.measure(gpio)
        self.assertIsNone(distance)
        self.assertEqual(hc_sr04.MAX_ATTEMPTS, gpio.triggers)
        self.assertIn("ERROR:hc_sr04:HC-SR04: no distance (0 valid of {0} pings, dropped: {0} no echo)".format(
            hc_sr04.MAX_ATTEMPTS), logs)

    def test_two_runs_never_ping_at_once(self):
        os.makedirs(os.path.dirname(self.lock))
        with open(self.lock, "w") as held:
            fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
            gpio = FakeGPIO([("echo", 0.009, ECHO_93_CM)] * 20)
            distance, logs = self.measure(gpio)
        self.assertIsNone(distance)
        self.assertEqual(0, gpio.triggers)
        self.assertIn("WARNING:hc_sr04:HC-SR04: another run is measuring, skipped", logs)
        self.assertAlmostEqual(93, self.measure(FakeGPIO([("echo", 0.009, ECHO_93_CM)] * 20))[0], delta=0.05)

    def test_real_pings_of_grangette(self):
        # 20 consecutive pings of the empty tank, measured on grangette on 2026-12-13 at 02:01 (the first 20 of the
        # experiments): 95.41 and 92.02 more than 1.5 cm from their median (93.665), left out
        pings = [93.65, 92.87, 93.36, 95.41, 94.11, 92.87, 94.98, 93.25, 93.66, 94.98,
                 93.29, 93.63, 92.79, 93.69, 94.57, 93.67, 92.02, 94.99, 94.15, 94.11]
        distance, logs = self.measure(FakeGPIO([("echo", 0.009, cm / CM_PER_SECOND) for cm in pings]))
        self.assertAlmostEqual(93.81, distance, delta=0.05)  # the mean of the 18 others: 93.8122
        self.assertIn("mean of 18 pings close to their median", logs)


if __name__ == "__main__":
    unittest.main()
