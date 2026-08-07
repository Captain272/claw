"""
Bluetooth 'hands-free' trap detection: warn only when the SAME Bluetooth device is both
the default mic and the default speakers (the route that degrades all audio).
"""
from core import audio


def test_same_bluetooth_device_is_flagged():
    devs = {"input": {"name": "ULT WEAR", "bluetooth": True, "transport": "bluetooth"},
            "output": {"name": "ULT WEAR", "bluetooth": True, "transport": "bluetooth"}}
    msg = audio.mic_conflict(devs)
    assert msg and "ULT WEAR" in msg and "non-Bluetooth" in msg


def test_bluetooth_out_but_non_bt_mic_is_fine():
    # the recommended setup: USB/built-in mic in, Bluetooth headset out -> no conflict
    devs = {"input": {"name": "USB Camera", "bluetooth": False, "transport": "usb"},
            "output": {"name": "ULT WEAR", "bluetooth": True, "transport": "bluetooth"}}
    assert audio.mic_conflict(devs) is None


def test_two_different_bluetooth_devices_not_flagged():
    devs = {"input": {"name": "Buds Mic", "bluetooth": True, "transport": "bluetooth"},
            "output": {"name": "Soundbar", "bluetooth": True, "transport": "bluetooth"}}
    assert audio.mic_conflict(devs) is None


def test_default_devices_parses_profiler(monkeypatch):
    fake = {"SPAudioDataType": [{"_items": [
        {"_name": "ULT WEAR", "coreaudio_device_transport": "coreaudio_device_type_bluetooth",
         "coreaudio_default_audio_input_device": "spaudio_yes"},
        {"_name": "ULT WEAR", "coreaudio_device_transport": "coreaudio_device_type_bluetooth",
         "coreaudio_default_audio_output_device": "spaudio_yes"},
        {"_name": "USB Camera", "coreaudio_device_transport": "coreaudio_device_type_usb"}]}]}
    monkeypatch.setattr(audio, "_profiler", lambda: fake)
    d = audio.default_devices()
    assert d["input"]["name"] == "ULT WEAR" and d["input"]["bluetooth"] is True
    assert d["output"]["bluetooth"] is True
    assert audio.mic_conflict(d) is not None
