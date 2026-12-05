"""This checkout must still be the eval's environment, byte for byte."""

from tweval import parity


def test_mirrored_files_and_fingerprint_match_the_eval():
    assert parity.load_manifest() is not None, "ENVIRONMENT_MANIFEST.json is missing"
    assert parity.check_manifest() == []
