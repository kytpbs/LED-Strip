#!/usr/bin/env python3
# /// script
# requires-python = ">=3.10"
# dependencies = ["numpy", "sounddevice>=0.4.7"]
# ///
"""music_sync.py for Windows, listening to Voicemeeter instead of PulseAudio.

Everything but the audio capture comes from music_sync.py, so keep both files in the same folder.

In Voicemeeter, turn on B1 on every strip the lights should react to, next to the A1 that sends it to
the speakers. Leave B1 off on your microphone, or the lights will react to that too.

Usage:
  uv run tools/music_sync_voicemeeter.py                     stream to the strip
  uv run tools/music_sync_voicemeeter.py --preview           also show the color in the terminal
  uv run tools/music_sync_voicemeeter.py --beats-only        only flash on beats, with a new color each time
  uv run tools/music_sync_voicemeeter.py --no-beats          ignore beats, only follow the volume and frequency
  uv run tools/music_sync_voicemeeter.py --cycle-hue         slowly change which color each frequency has
  uv run tools/music_sync_voicemeeter.py --dry-run           only show it in the terminal, don't touch the strip
  uv run tools/music_sync_voicemeeter.py --speaker-latency 80   for an AV receiver that plays 80 ms late
  uv run tools/music_sync_voicemeeter.py --device "Out B2"   listen to another Voicemeeter output
  uv run tools/music_sync_voicemeeter.py --list-devices      show the outputs --device can use

Without uv: pip install numpy sounddevice, then use python instead of uv run.

The strip goes back to its normal mode when the music stops or this script exits.
"""

import argparse
import itertools
import os
import queue
import signal
import sys
import time
from collections.abc import Iterator
from typing import Any, final

import numpy as np
import sounddevice as sd

from music_sync import (CAPTURE_LATENCY, HOP, HUE_CYCLE_TIME, NETWORK_LATENCY, RATE, Analyzer, Args, Chunk, Strip,
                        delayed, hue_reaction_time, print_preview, reaction_time, to_rgbw)

# B1 is called "Voicemeeter Out B1" in newer versions and "VoiceMeeter Output" in older ones
DEFAULT_DEVICES = ("voicemeeter out b1", "voicemeeter output")
STALL_TIMEOUT = 2.0  # seconds without any audio, not even silence, before connecting again


def recording_devices() -> dict[int, str]:
    """Index and name of everything we can record from. WASAPI only, the other APIs list the same devices again."""
    return {
        device["index"]: device["name"]
        for device in sd.query_devices()
        if device["max_input_channels"] > 0 and sd.query_hostapis(device["hostapi"])["name"] == "Windows WASAPI"
    }


def find_device(wanted: str | None) -> int | None:
    names = DEFAULT_DEVICES if wanted is None else (wanted.lower(),)
    devices = recording_devices()
    for name in names:
        for index, device in devices.items():
            if name in device.lower():
                return index
    return None


@final
class VoicemeeterAudio:
    """Captures one of Voicemeeter's outputs, and connects again when it goes away, like after sleep."""

    def __init__(self, device: str | None = None) -> None:
        self.device = device
        index = find_device(device)
        if index is None:
            found = "\n".join(f"  {name}" for name in recording_devices().values()) or "  (none)"
            sys.exit(f"Can't find {device or 'the Voicemeeter B1 output'}. Is Voicemeeter installed?\n"
                     + f"These can be used with --device:\n{found}")
        print(f"Using {recording_devices()[index]}")

    def chunks(self) -> Iterator[Chunk]:
        while True:
            try:
                yield from self._record()
            except sd.PortAudioError as error:
                print(f"\nCan't record from Voicemeeter: {error}", file=sys.stderr)
            time.sleep(1)
            # PortAudio only looks for devices when it starts
            sd._terminate()
            sd._initialize()

    def _record(self) -> Iterator[Chunk]:
        """Returns when the audio stops coming in."""
        index = find_device(self.device)
        if index is None:
            return
        received: queue.SimpleQueue[Chunk] = queue.SimpleQueue()

        def callback(data: Chunk, _frames: int, _time: Any, _status: sd.CallbackFlags) -> None:
            # Voicemeeter outputs have 8 channels, but stereo music only uses the first 2.
            # Dividing by 2 instead of 8 keeps that as loud as it is in music_sync.py
            received.put(data.sum(axis=1) / 2)

        with sd.InputStream(
            device=index,
            channels=sd.query_devices(index)["max_input_channels"],
            samplerate=RATE,
            blocksize=HOP,
            dtype="float32",
            latency="low",
            # lets Windows resample when Voicemeeter isn't running at 48 kHz
            extra_settings=sd.WasapiSettings(auto_convert=True),
            callback=callback,
        ):
            while True:
                try:
                    chunk = received.get(timeout=STALL_TIMEOUT)
                except queue.Empty:
                    return
                yield chunk


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    _ = parser.add_argument("--host", default=Args.host, help="IP of the strip (default: %(default)s)")
    _ = parser.add_argument("--port", type=int, default=Args.port, help="UDP port of the strip (default: %(default)s)")
    _ = parser.add_argument("--device", help="part of the name of the output to listen to (default: Voicemeeter's B1)")
    _ = parser.add_argument("--list-devices", action="store_true", help="show what --device can use, then exit")
    _ = parser.add_argument("--beats", action=argparse.BooleanOptionalAction,
                            help="flash and nudge the hue on beats (default: on)")
    _ = parser.add_argument("--beats-only", action="store_true",
                            help="only flash on beats, ignoring the volume and frequency")
    _ = parser.add_argument("--cycle-hue", action="store_true",
                            help=f"slowly rotate the color of every frequency, once every {HUE_CYCLE_TIME:g} seconds")
    _ = parser.add_argument("--preview", action="store_true", help="also show the color in the terminal")
    _ = parser.add_argument("--dry-run", action="store_true", help="only show the color in the terminal")
    _ = parser.add_argument("--speaker-latency", type=float, default=Args.speaker_latency, metavar="MS",
                            help="how many ms late the speakers play, we subtract our own latency (default: %(default)g)")
    args = parser.parse_args(namespace=Args())
    if args.list_devices:
        print("\n".join(recording_devices().values()))
        return
    if not 0 <= args.speaker_latency <= 10_000:
        parser.error("--speaker-latency must be between 0 and 10000 ms")
    if args.beats_only and not args.beats:
        parser.error("--beats-only can't be used with --no-beats")
    if args.beats_only and args.cycle_hue:
        parser.error("--cycle-hue can't be used with --beats-only, which already changes color on every beat")

    if sys.platform == "win32":
        # so that closing the window cleans up the same way Ctrl+C does
        _ = signal.signal(signal.SIGBREAK, signal.default_int_handler)
        _ = os.system("")  # makes the old Windows console understand the colors of --preview

    # The hue is slower than the brightness, so it gets its own shorter delay to have both match the speakers
    delay = hue_delay = 0.0
    if args.speaker_latency > 0:
        speaker_latency = args.speaker_latency / 1000
        own_latency = CAPTURE_LATENCY + reaction_time(args.beats, args.beats_only) + NETWORK_LATENCY
        delay = max(speaker_latency - own_latency, 0.0)
        print(f"Matching speakers that are {args.speaker_latency:.0f} ms late:")
        print(f"  brightness is already about {own_latency * 1000:.0f} ms late, adding {delay * 1000:.0f} ms")
        if not args.beats_only:  # there the hue only changes on beats
            own_latency = CAPTURE_LATENCY + hue_reaction_time() + NETWORK_LATENCY
            hue_delay = max(speaker_latency - own_latency, 0.0)
            print(f"  hue is already about {own_latency * 1000:.0f} ms late, adding {hue_delay * 1000:.0f} ms")

    audio = VoicemeeterAudio(args.device)  # before the strip, so a missing device doesn't leave it turned on
    strip = None
    if not args.dry_run:
        strip = Strip(args.host, args.port)
        try:
            strip.prepare()
        except OSError as error:
            sys.exit(f"Can't reach the strip at {args.host}: {error}")

    analyzer = Analyzer(detect_beats=args.beats, beats_only=args.beats_only, cycle_hue=args.cycle_hue)
    print("Listening, press Ctrl+C to stop")
    try:
        chunks, hue_chunks = itertools.tee(audio.chunks())
        for chunk, hue_chunk in zip(delayed(chunks, delay), delayed(hue_chunks, hue_delay)):
            hsv = analyzer.update(chunk, hue_chunk)
            if strip and hsv:
                strip.show(to_rgbw(*hsv))
            if args.preview or args.dry_run:
                print_preview(hsv, analyzer)
    except KeyboardInterrupt:
        print()
    finally:
        if strip:
            strip.release()


if __name__ == "__main__":
    main()
