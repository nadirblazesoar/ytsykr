# 📡 free trading signals — daily picks: https://194-242-56-10.sslip.io/m/gh
"""Low-gain mic handling: threshold start + gain normalisation.

Regression context: a real laptop mic measured silence RMS ~0.7 and
speech RMS 22-194, below SpeechRecognition's default energy_threshold
of 300, so push-to-talk reported "nothing heard" every time.
"""
import array
import sys
import unittest

from winfall.voice import _INITIAL_ENERGY_THRESHOLD, _make_recogniser, normalise_gain


def pcm(samples):
    a = array.array("h", samples)
    if sys.byteorder == "big":
        a.byteswap()
    return a.tobytes()


def peak(raw):
    a = array.array("h")
    a.frombytes(raw)
    if sys.byteorder == "big":
        a.byteswap()
    return max((abs(s) for s in a), default=0)


class NormaliseGainTests(unittest.TestCase):
    def test_quiet_speech_is_boosted_toward_target(self):
        # Peak 1545 was the loudest burst measured on the low-gain mic.
        raw = pcm([0, 500, -1545, 900, -200])
        boosted = normalise_gain(raw)
        self.assertGreater(peak(boosted), 20000)
        self.assertLessEqual(peak(boosted), 32767)

    def test_loud_audio_unchanged(self):
        raw = pcm([0, 20000, -25000, 10000])
        self.assertEqual(normalise_gain(raw), raw)

    def test_silence_stays_silence(self):
        raw = pcm([0, 0, 0, 0])
        self.assertEqual(normalise_gain(raw), raw)

    def test_gain_is_capped(self):
        raw = pcm([10, -10])  # near-silence must not become full scale
        self.assertLessEqual(peak(normalise_gain(raw)), 10 * 40)

    def test_non_16bit_unchanged(self):
        raw = bytes([1, 2, 3, 4])
        self.assertEqual(normalise_gain(raw, sample_width=1), raw)


class RecogniserSetupTests(unittest.TestCase):
    def test_starts_below_low_gain_speech(self):
        class FakeRecognizer:
            energy_threshold = 300
            dynamic_energy_threshold = True

        class FakeSR:
            Recognizer = FakeRecognizer

        recogniser = _make_recogniser(FakeSR)
        # Speech RMS on the measured mic was 22-194; the start threshold
        # must sit inside that range, not at the 300 default.
        self.assertEqual(recogniser.energy_threshold, _INITIAL_ENERGY_THRESHOLD)
        self.assertLess(recogniser.energy_threshold, 100)
        self.assertTrue(recogniser.dynamic_energy_threshold)


if __name__ == "__main__":
    unittest.main()
