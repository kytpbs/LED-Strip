#!/usr/bin/env python3
# /// script
# requires-python = ">=3.10"
# dependencies = ["numpy"]
# ///
"""Make the LED strip react to whatever is playing on this computer.

  brightness  how loud it is, scaled to the recent loudest part of the song
  hue         the loudest frequency, red (bass) to magenta (treble)
  saturation  how much that frequency stands out from the rest
  beats       every kick flashes to full brightness and nudges the hue. With speakers that are late enough, it listens
              ahead to tell kicks and bass notes apart

Usage:
  python3 tools/music_sync.py              stream to the strip
  python3 tools/music_sync.py --preview    also show the color in the terminal
  python3 tools/music_sync.py --beats-only only flash on beats, dark in between, with a new color each time
  python3 tools/music_sync.py --speaker-latency 300 --no-look-ahead   find kicks without listening ahead
  python3 tools/music_sync.py --tempo      flash evenly on the song's tempo, instead of on every kick
  python3 tools/music_sync.py --no-beats   ignore beats, only follow the volume and frequency
  python3 tools/music_sync.py --cycle-hue  slowly change which color each frequency has, so treble turns red, then green...
  python3 tools/music_sync.py --dry-run    only show it in the terminal, don't touch the strip
  python3 tools/music_sync.py --speaker-latency 200   for speakers that play 200 ms late, like Bluetooth ones
  python3 tools/music_sync.py --speaker-latency 390 --auto-scale-fft   also use that time to find the hue more precisely

The strip goes back to its normal mode when the music stops or this script exits.
If the Spotify app is playing on this computer, it also adapts right away to new songs and reacts faster to a pause.
"""

import argparse
import bisect
import colorsys
import itertools
import json
import math
import signal
import socket
import subprocess
import sys
import threading
import time
import urllib.request
from collections import deque
from collections.abc import Iterator
from http.client import HTTPResponse
from typing import IO, cast, final

import numpy as np
import numpy.typing as npt

FloatArray = npt.NDArray[np.floating]
Chunk = npt.NDArray[np.float32]  # what parec sends us
HSV = tuple[float, float, float]  # each 0-1
RGBW = tuple[int, int, int, int]  # each 0-255

RATE = 48000
HOP = 800  # samples per update, 60 updates a second
DT = HOP / RATE

# ---- Things to play with ----
FFT_SIZE = 16384  # bigger separates bass notes better, but makes the hue react slower
AUTO_FFT_SIZES = range(4096, 65536 + 1, 1024)  # what --auto-scale-fft picks from. Bigger blends too many notes together
LOUDNESS_WINDOW = 1024
LOW_HZ, HIGH_HZ = 500, 4000  # these map to the two ends of the hue range
HUE_RANGE = 300  # degrees, 0 is red and 300 is magenta. 360 makes both ends red, which looks more random
HUE_SMOOTHING = 0.15  # seconds
HUE_CYCLE_TIME = 180.0  # seconds for the colors of all frequencies to go once around the color wheel, with --cycle-hue
MIN_SATURATION = 0.50
CONTRAST = 1.0  # higher makes quiet parts darker and beats stand out more. The strip adds its own gamma of 2.2
FADE_TIME = 0.23  # seconds, how slowly the brightness falls after a beat
GAIN_MEMORY = 10.0  # seconds, how slowly it adapts when the music gets quieter
SILENCE_RMS = 3e-4
SILENCE_HOLD = 2.0  # seconds of silence before giving the strip back
PAUSE_HOLD = 0.3  # same, but when Spotify says it was paused. Long enough for the light to fade first
NEW_SONG_GAIN = 0.3  # how much of the last song's loudness is remembered. 0 makes even the quietest intro bright

BEAT_SENSITIVITY = 2.0  # lower catches softer beats, but also more false ones
BEAT_MIN_GAP = 0.2  # seconds, so one kick isn't counted twice
BEAT_FADE_TIME = 0.15  # seconds, how slowly the flash fades
BEAT_HUE_KICK = 40  # degrees the hue jumps on a beat, 0 turns it off
CYCLE_BEAT_HUE_KICK = 15  # same, but with --cycle-hue. Bigger jumps turn red into yellow, which looks white
BEAT_HUE_FADE_TIME = 0.25  # seconds, how slowly the hue drifts back
BEAT_HEADROOM = 0.35  # how much brightness is kept for beats, 0 turns the flash off
BEAT_TIMEOUT = 3.0  # seconds without a kick before the flashes stop and the volume gets that brightness back

# Only used when --speaker-latency leaves enough time for it
LOOK_AHEAD = 0.2  # seconds of audio after a hit that are used to decide if it was a kick
KICK_STRENGTH = 0.55  # how strong a kick has to be compared to the strong ones around it. Lower catches softer kicks
KICK_RING_PENALTY = 0.6  # how much weaker a hit counts when it keeps ringing, like bass notes do
KICK_CLICK_BONUS = 0.6  # how much of the strength depends on also hearing the click of the drum
KICK_MIN_GAP = 0.1  # seconds, shorter than BEAT_MIN_GAP because looking ahead is less easily fooled
KICK_MEMORY = 4.0  # seconds of earlier hits to compare with

# Only used with --tempo
MIN_BPM, MAX_BPM = 75, 180  # songs outside of this get flashes at half or double their tempo
USUAL_BPM = 120  # when a song could be either 80 or 160, the one closest to this wins
TEMPO_MEMORY = 8.0  # seconds of music used to find the tempo. Longer is steadier, but slower to notice a new one
TEMPO_LOCK_TIME = 1.5  # seconds the tempo has to stay the same before it's trusted

# How late the lights are, besides the analysis. That part is measured by reaction_time() and hue_reaction_time()
CAPTURE_LATENCY = 0.010  # seconds, how much audio parec collects before giving it to us
NETWORK_LATENCY = 0.007  # seconds, about half of what `ping` shows for the strip

DRGBW = 3  # packet type, see include/LiveStream.h
LIVE_TIMEOUT = 1  # seconds the strip waits for us before going back to its normal mode
MODE_OFF, MODE_NORMAL = -1, 0


def a_weighting(hz: FloatArray) -> FloatArray:
    """How loud each frequency sounds to a human ear. Without this the loudest one is nearly always bass."""
    f2 = hz**2
    weights: FloatArray = (
        12194**2 * f2**2
        / ((f2 + 20.6**2) * np.sqrt((f2 + 107.7**2) * (f2 + 737.9**2)) * (f2 + 12194**2))
    )
    return weights


def loudness(samples: FloatArray) -> float:
    return math.sqrt(np.mean(samples[-LOUDNESS_WINDOW:] ** 2))


@final
class TempoTracker:
    """Finds the tempo and predicts when each beat lands, so extra hits between beats are ignored and quiet ones aren't.

    The tempo is how far the song has to be shifted for its hits to line up with themselves. The beats are the evenly
    spaced moments with the most hits on them, like in "Dynamic Programming Beat Tracking" by Ellis, but in real time.
    """

    HISTORY = round(TEMPO_MEMORY / DT)  # updates, like all the other times in here
    FIRST_GUESS = round(2.0 / DT)
    GUESS_EVERY = round(0.25 / DT)
    MULTIPLES = ((1, 1.0), (2, 1.0), (3, 0.5), (4, 1.0))  # a real tempo also lines up after 2, 3 and 4 beats
    MOMENTUM = 0.9  # how much the earlier beats count compared to a new hit
    STEADINESS = 6.0  # higher allows less variation between beats

    def __init__(self) -> None:
        bpm = np.arange(MIN_BPM, MAX_BPM, 0.5)
        self.periods: FloatArray = 60 / bpm / DT
        self.usual: FloatArray = np.exp(-0.5 * (np.log2(bpm / USUAL_BPM) / 0.9) ** 2)
        self.scores: FloatArray = np.zeros(len(bpm))
        self.period = 60 / USUAL_BPM / DT
        self.steady_period = self.period
        self.steady_since = 0
        self.hits: FloatArray = np.zeros(self.HISTORY)
        self.beat_scores: FloatArray = np.zeros(self.HISTORY)  # how likely each update was a beat
        self.now = 0
        self.last_beat = 0
        self.next_beat: int | None = None

    @property
    def bpm(self) -> float:
        return 60 / (self.period * DT)

    @property
    def locked(self) -> bool:
        return self.now >= self.FIRST_GUESS and self.now - self.steady_since >= TEMPO_LOCK_TIME / DT

    def update(self, hit: float) -> bool:
        """Takes how hard something was hit just now. Returns True on a beat."""
        self.now += 1
        self.hits = np.append(self.hits[1:], hit)
        score = (1 - self.MOMENTUM) * hit + self.MOMENTUM * self._best_previous(self.beat_scores)
        self.beat_scores = np.append(self.beat_scores[1:], score)
        if self.now >= self.FIRST_GUESS and self.now % self.GUESS_EVERY == 0:
            self._find_tempo()

        beat = self.next_beat is not None and self.now >= self.next_beat
        if beat:
            self.last_beat = self.now
            self.next_beat = None
        # wait until halfway, to know as much as possible about the current beat
        if self.next_beat is None and self.now >= self.last_beat + self.period / 2:
            self.next_beat = self.now + self._time_to_next_beat()
        return beat

    def _best_previous(self, beat_scores: FloatArray) -> float:
        """The score of the best beat to come before this update, which should be about one period ago."""
        ago = np.arange(round(self.period / 2), round(self.period * 2) + 1)
        closeness = np.exp(-0.5 * (self.STEADINESS * np.log(ago / self.period)) ** 2)
        return float(np.max(closeness * beat_scores[len(beat_scores) - ago]))

    def _time_to_next_beat(self) -> int:
        count = round(self.period)
        future = self.beat_scores
        for _ in range(count):  # continue as if nothing else gets hit
            future = np.append(future, self._best_previous(future))
        ahead = np.arange(1, count + 1)
        expected = np.exp(-0.5 * ((ahead - self.period / 2) / (self.period / 2)) ** 2)
        return int(np.argmax(future[-count:] * expected)) + 1

    def _find_tempo(self) -> None:
        count = min(self.now, self.HISTORY)
        hits = self.hits[-count:] - np.mean(self.hits[-count:])
        spectrum = np.fft.rfft(hits, 2 * count)
        similarity = np.fft.irfft(np.abs(spectrum) ** 2)[:count]  # to itself, for each shift
        if similarity[0] <= 0:
            return
        shifts = np.arange(count)
        overlap = np.maximum(count - shifts, count / 3)
        similarity = np.convolve(similarity / similarity[0], (0.25, 0.5, 0.25), "same") * count / overlap

        scores = np.zeros(len(self.periods))
        for multiple, weight in self.MULTIPLES:
            scores += weight * np.interp(self.periods * multiple, shifts, similarity, right=0)
        self.scores = 0.8 * self.scores + 0.2 * np.maximum(scores, 0) * self.usual
        self.period = self.periods.item(int(np.argmax(self.scores)))
        if abs(self.period / self.steady_period - 1) > 0.04:
            self.steady_period = self.period
            self.steady_since = self.now


@final
class BeatDetector:
    """Finds kicks by looking for sudden rises in the bass, compared to the last 1.5 seconds.

    Once the tempo is known, the beats come from that instead, for as long as there are kicks.
    """

    FFT_SIZE = 2048
    MIN_RISE = 0.02  # ignores tiny wobbles when the bass is steady
    HISTORY = round(1.5 / DT)  # updates

    def __init__(self, follow_tempo: bool = True) -> None:
        self.follow_tempo = follow_tempo
        self.window = np.hanning(self.FFT_SIZE) * 4 / self.FFT_SIZE
        hz = np.fft.rfftfreq(self.FFT_SIZE, 1 / RATE)
        self.bass = (hz >= 30) & (hz <= 150)
        self.audible = (hz >= 30) & (hz <= 8000)
        self.previous: FloatArray | None = None
        self.rises: deque[float] = deque(maxlen=self.HISTORY)
        self.usual_bass_rise = self.usual_rise = 1e-3
        self.since_kick = math.inf
        self.since_beat = math.inf
        self.tempo = TempoTracker()

    def update(self, samples: FloatArray) -> bool:
        """Takes the newest samples, already scaled to a steady volume. Returns True on a beat."""
        self.since_kick += DT
        self.since_beat += DT
        # log, because a kick should count the same on top of loud and quiet bass
        spectrum = np.log1p(10 * np.abs(np.fft.rfft(samples[-self.FFT_SIZE:] * self.window)))
        rises = np.zeros(len(spectrum)) if self.previous is None else np.maximum(spectrum - self.previous, 0)
        self.previous = spectrum
        bass_rise = float(np.mean(rises[self.bass]))
        kick = self._is_kick(bass_rise)

        # the tempo also uses snares, hi-hats and so on, compared to how strong they usually are in this song
        rise = float(np.mean(rises[self.audible]))
        self.usual_bass_rise += (bass_rise - self.usual_bass_rise) * 0.01
        self.usual_rise += (rise - self.usual_rise) * 0.01
        hit = bass_rise / (self.usual_bass_rise + 1e-3) + rise / (self.usual_rise + 1e-4)
        on_tempo = self.tempo.update(min(hit, 12.0))

        beat = on_tempo and self.since_kick < BEAT_TIMEOUT if self.follow_tempo and self.tempo.locked else kick
        beat = beat and self.since_beat >= BEAT_MIN_GAP
        if beat:
            self.since_beat = 0.0
        return beat

    def _is_kick(self, rise: float) -> bool:
        kick = False
        if len(self.rises) >= self.HISTORY // 3:
            threshold = float(np.mean(self.rises) + BEAT_SENSITIVITY * np.std(self.rises))
            kick = rise > max(threshold, self.MIN_RISE) and self.since_kick >= BEAT_MIN_GAP
        self.rises.append(rise)
        if kick:
            self.since_kick = 0.0
        return kick


@final
class LookAheadBeatDetector:
    """Finds kicks LOOK_AHEAD seconds after they happen, because by then it's clear what they were.

    A kick is the strongest hit around, starts with a click and dies out quickly. A bass note keeps ringing.
    """

    FFT_SIZE = 2048
    MIN_RISE = 0.02
    AHEAD = round(LOOK_AHEAD / DT)  # updates, like the ones below
    MIN_GAP = round(KICK_MIN_GAP / DT)
    MEMORY = round(KICK_MEMORY / DT)

    def __init__(self) -> None:
        self.samples: FloatArray = np.zeros(self.FFT_SIZE)
        self.window = np.hanning(self.FFT_SIZE) * 4 / self.FFT_SIZE
        hz = np.fft.rfftfreq(self.FFT_SIZE, 1 / RATE)
        self.bass = (hz >= 30) & (hz <= 130)
        self.click = (hz >= 1500) & (hz <= 8000)
        self.previous: FloatArray | None = None
        self.peak_rms = SILENCE_RMS
        # the newest update is last, and the one being judged is AHEAD before it
        self.bass_rises: FloatArray = np.zeros(self.MEMORY + self.AHEAD + 1)
        self.click_rises: FloatArray = np.zeros(self.MEMORY + self.AHEAD + 1)
        self.bass_levels: FloatArray = np.zeros(self.MEMORY + self.AHEAD + 1)
        self.strengths: deque[tuple[float, float]] = deque()  # (seconds, strength) of the hits so far
        self.seconds = 0.0
        self.since_kick = math.inf

    def new_song(self) -> None:
        self.peak_rms = max(self.peak_rms * NEW_SONG_GAIN, SILENCE_RMS)
        self.strengths.clear()
        self.since_kick = math.inf

    def update(self, chunk: Chunk) -> bool:
        """Returns True if there was a kick LOOK_AHEAD seconds before the end of this chunk."""
        self.seconds += DT
        self.since_kick += DT
        self.samples = np.concatenate((self.samples[len(chunk):], chunk))
        self.peak_rms = max(loudness(self.samples), self.peak_rms * math.exp(-DT / GAIN_MEMORY), SILENCE_RMS)

        levels = np.abs(np.fft.rfft(self.samples / self.peak_rms * self.window))
        spectrum = np.log1p(10 * levels)
        rises = np.zeros(len(spectrum)) if self.previous is None else np.maximum(spectrum - self.previous, 0)
        self.previous = spectrum
        self.bass_rises = np.append(self.bass_rises[1:], np.mean(rises[self.bass]))
        self.click_rises = np.append(self.click_rises[1:], np.mean(rises[self.click]))
        self.bass_levels = np.append(self.bass_levels[1:], np.linalg.norm(levels[self.bass]))

        strength = self._hit_strength()
        if strength is None:
            return False
        while self.strengths and self.strengths[0][0] < self.seconds - KICK_MEMORY:
            _ = self.strengths.popleft()
        self.strengths.append((self.seconds, strength))
        strong = float(np.percentile([strength for _, strength in self.strengths], 85))
        kick = len(self.strengths) >= 3 and strength >= KICK_STRENGTH * strong and self.since_kick >= KICK_MIN_GAP
        if kick:
            self.since_kick = 0.0
        return kick

    def _hit_strength(self) -> float | None:
        """How much the update being judged is like a kick, or None if nothing was hit then."""
        hit = self.MEMORY  # its index
        rise = float(self.bass_rises[hit])
        if rise <= self.MIN_RISE or rise < np.max(self.bass_rises[hit - self.MIN_GAP:hit + self.MIN_GAP + 1]):
            return None
        strength = float(np.sum(self.bass_rises[hit - 1:hit + 2]))
        ringing = float(self.bass_levels[-1] / (np.max(self.bass_levels[hit:hit + 5]) + 1e-9))
        click = float(np.max(self.click_rises[hit - 1:hit + 2]) / (np.percentile(self.click_rises, 95) + 1e-6))
        strength *= 1 - KICK_RING_PENALTY * min(ringing, 1.0)
        strength *= 1 - KICK_CLICK_BONUS + KICK_CLICK_BONUS * min(click, 1.0)
        return strength


@final
class Analyzer:
    def __init__(self, detect_beats: bool = True, beats_only: bool = False, cycle_hue: bool = False,
                 fft_size: int = FFT_SIZE, follow_tempo: bool = False, look_ahead: bool = False) -> None:
        self.detect_beats = detect_beats
        self.beats_only = beats_only
        self.cycle_hue = cycle_hue
        self.beat_hue = 0.0  # degrees, only used by beats_only
        self.samples: FloatArray = np.zeros(BeatDetector.FFT_SIZE)  # for the brightness and beats
        self.hue_samples: FloatArray = np.zeros(fft_size)
        self.window = np.hanning(fft_size)
        hz = np.fft.rfftfreq(fft_size, 1 / RATE)
        self.peak_bins = max(round(6 * fft_size / RATE), 2)  # 6 Hz, so the saturation doesn't depend on fft_size
        self.audible = (hz >= 40) & (hz <= 8000)
        self.hz = hz[self.audible]
        self.weights = a_weighting(self.hz)
        self.peak_rms = SILENCE_RMS
        self.position = 0.0  # 0 is LOW_HZ, 1 is HIGH_HZ
        self.hue_offset = 0.0  # degrees, only changes with cycle_hue
        self.saturation = 1.0
        self.volume = 0.0
        self.beats = BeatDetector(follow_tempo)
        self.kicks = LookAheadBeatDetector() if look_ahead else None  # replaces self.beats
        self.flash = 0.0  # 1 right on a beat, then fades to 0
        self.hue_kick = 0.0  # same, but for the hue
        self.volume_limit = 1.0
        self.silent_for = SILENCE_HOLD  # leave the strip alone until something plays
        self.loudest_hz = 0.0

    def new_song(self) -> None:
        """Forgets how loud the last song was and what its beats looked like."""
        self.peak_rms = max(self.peak_rms * NEW_SONG_GAIN, SILENCE_RMS)
        self.beats = BeatDetector(self.beats.follow_tempo)
        if self.kicks:
            self.kicks.new_song()

    def update(self, chunk: Chunk, hue_chunk: Chunk, kick_chunk: Chunk | None = None,
               silence_hold: float = SILENCE_HOLD) -> HSV | None:
        """Returns (hue, saturation, value), each 0-1, or None when nothing is playing.

        hue_chunk can be newer audio than chunk, because the hue takes longer to react. Same for kick_chunk, which is
        only used with look_ahead.
        """
        kick = self.kicks is not None and self.kicks.update(chunk if kick_chunk is None else kick_chunk)
        self.samples = np.concatenate((self.samples[len(chunk):], chunk))
        self.hue_samples = np.concatenate((self.hue_samples[len(hue_chunk):], hue_chunk))
        rms = loudness(self.samples)
        if loudness(self.hue_samples) >= SILENCE_RMS:
            self._update_color()

        self.volume *= math.exp(-DT / FADE_TIME)
        self.flash *= math.exp(-DT / BEAT_FADE_TIME)
        self.hue_kick *= math.exp(-DT / BEAT_HUE_FADE_TIME)
        if self.cycle_hue:
            self.hue_offset = (self.hue_offset + 360 * DT / HUE_CYCLE_TIME) % 360
        if rms < SILENCE_RMS:
            self.silent_for += DT
            if self.silent_for >= silence_hold:
                self.silent_for = max(self.silent_for, SILENCE_HOLD)  # stay silent if silence_hold goes back up
                return None
        else:
            self.silent_for = 0.0
            self.peak_rms = max(rms, self.peak_rms * math.exp(-DT / GAIN_MEMORY))
            self.volume = max(self.volume, math.pow(rms / self.peak_rms, CONTRAST))
            if self.detect_beats and (kick if self.kicks else self.beats.update(self.samples / self.peak_rms)):
                self.flash = self.hue_kick = 1.0
                self.beat_hue = (self.beat_hue + BEAT_HUE_KICK) % 360

        if self.beats_only:
            return self.beat_hue / 360, 1.0, self.flash

        # songs without a clear beat get the full brightness range for the volume
        limit = 1 - BEAT_HEADROOM if (self.kicks or self.beats).since_kick < BEAT_TIMEOUT else 1.0
        self.volume_limit += (limit - self.volume_limit) * (1 - math.exp(-DT / 0.5))

        base = self.volume * self.volume_limit
        value = base + (1 - base) * self.flash if BEAT_HEADROOM > 0 else base
        saturation = self.saturation
        hue_kick = BEAT_HUE_KICK
        if self.cycle_hue:
            # the flash also brightens the white LED, which washes out every color except blue
            saturation += (1 - saturation) * self.flash
            hue_kick = CYCLE_BEAT_HUE_KICK
        hue = (self.position * HUE_RANGE + self.hue_offset + self.hue_kick * hue_kick) % 360 / 360
        return hue, saturation, value

    def _update_color(self) -> None:
        spectrum = np.abs(np.fft.rfft(self.hue_samples * self.window))[self.audible] * self.weights
        power = spectrum**2
        total = float(np.sum(power))
        if total <= 0:
            return
        peak = int(power.argmax())
        self.loudest_hz = self.hz.item(peak)

        position = math.log(self.loudest_hz / LOW_HZ) / math.log(HIGH_HZ / LOW_HZ)
        position = min(max(position, 0.0), 1.0)
        # a pure tone has nearly all of its power this close to the peak
        share = float(np.sum(power[max(peak - self.peak_bins, 0):peak + self.peak_bins + 1])) / total
        saturation = MIN_SATURATION + (1 - MIN_SATURATION) * min(share * 2, 1.0)

        step = 1 - math.exp(-DT / HUE_SMOOTHING)
        self.position += (position - self.position) * step
        self.saturation += (saturation - self.saturation) * step


def reaction_time(detect_beats: bool, beats_only: bool, follow_tempo: bool = False) -> float:
    """How many seconds after a kick the brightness jumps, found by playing fake kicks to an Analyzer."""
    count = 20
    spacing = RATE // 2 + HOP // 16  # not a multiple of HOP, so the kicks land on different parts of a chunk
    t = np.arange(spacing) / RATE
    kick = 0.8 * np.sin(2 * np.pi * 60 * t) * np.exp(-t / 0.1)
    song = np.tile(kick, count).astype(np.float32)

    analyzer = Analyzer(detect_beats, beats_only, follow_tempo=follow_tempo)
    values: list[float] = []
    for end in range(HOP, len(song) + 1, HOP):
        chunk = song[end - HOP:end]
        hsv = analyzer.update(chunk, chunk)
        values.append(hsv[2] if hsv else 0.0)

    delays: list[float] = []
    for start in range(4 * spacing, len(song) - spacing, spacing):  # the beat detector needs the first few to settle
        first = start // HOP  # the first update that has heard some of this kick
        before = values[first - 1]
        after = values[first:first + round(0.2 / DT)]
        halfway = (before + max(after)) / 2
        if max(after) - before > 0.1:
            update = next(i for i, value in enumerate(after, first) if value >= halfway)
            delays.append((update + 1) * DT - start / RATE)
    return sum(delays) / len(delays) if delays else 0.0


def look_ahead_reaction_time() -> float:
    """How many seconds after a kick LookAheadBeatDetector finds it, measured with fake kicks like above."""
    count = 12
    spacing = RATE // 2 + HOP // 16
    t = np.arange(spacing) / RATE
    song = np.tile(0.8 * np.sin(2 * np.pi * 60 * t) * np.exp(-t / 0.1), count).astype(np.float32)

    detector = LookAheadBeatDetector()
    delays = [end / RATE % (spacing / RATE) for end in range(HOP, len(song) + 1, HOP)
              if detector.update(song[end - HOP:end])]
    return sum(delays) / len(delays)


def hue_reaction_time(fft_size: int = FFT_SIZE) -> float:
    """How many seconds after the loudest frequency changes the hue is halfway there, found by playing it two notes."""
    count = 6
    spacing = 2 * RATE + HOP // 6  # long enough for the hue to settle, and not a multiple of HOP like above
    t = np.arange(spacing) / RATE
    low, high = (0.5 * np.sin(2 * np.pi * hz * t) for hz in (LOW_HZ * 1.2, HIGH_HZ / 1.2))
    song = np.tile(np.concatenate((low, high)), count // 2).astype(np.float32)

    analyzer = Analyzer(detect_beats=False, fft_size=fft_size)
    positions: list[float] = []
    for end in range(HOP, len(song) + 1, HOP):
        chunk = song[end - HOP:end]
        _ = analyzer.update(chunk, chunk)
        positions.append(analyzer.position)

    delays: list[float] = []
    for start in range(spacing, len(song), spacing):
        first = start // HOP  # the first update that has heard some of this note
        before = positions[first - 1]
        after = positions[first:first + spacing // HOP]
        halfway = abs(after[-1] - before) / 2
        update = next(i for i, position in enumerate(after, first) if abs(position - before) >= halfway)
        delays.append((update + 1) * DT - start / RATE)
    return sum(delays) / len(delays)


def biggest_fft_size(max_reaction_time: float) -> int:
    """The biggest size whose hue still reacts within this many seconds, or the smallest one if none do."""
    fitting = bisect.bisect_right(AUTO_FFT_SIZES, max_reaction_time, key=hue_reaction_time)
    return AUTO_FFT_SIZES[max(fitting - 1, 0)]


def delayed(chunks: Iterator[Chunk], seconds: float) -> Iterator[Chunk]:
    """The same audio, but this many seconds later."""
    waiting: Chunk = np.zeros(round(seconds * RATE), dtype=np.float32)
    for chunk in chunks:
        waiting = np.concatenate((waiting, chunk))
        yield waiting[:len(chunk)]
        waiting = waiting[len(chunk):]


def to_rgbw(hue: float, saturation: float, value: float) -> RGBW:
    """Same conversion as SimpleColor in lib/Color, so colors match the ones picked in the app."""
    r, g, b = colorsys.hsv_to_rgb(hue, saturation, value)
    w = (1 - saturation) * value
    return round(r * 255), round(g * 255), round(b * 255), round(w * 255)


@final
class SystemAudio:
    """Captures what the speakers are playing, and follows along when the default output changes."""

    def __init__(self, device: str | None = None) -> None:
        self.device = device
        self.process: subprocess.Popen[bytes] | None = None
        self.closed = False
        if device is None:
            threading.Thread(target=self._follow_default_output, daemon=True).start()

    def chunks(self) -> Iterator[Chunk]:
        while not self.closed:
            started = time.monotonic()
            self.process = subprocess.Popen(
                ["parec", f"--device={self.device or '@DEFAULT_MONITOR@'}", "--format=float32le",
                 f"--rate={RATE}", "--channels=1", "--latency-msec=10", "--raw"],
                stdout=subprocess.PIPE,
            )
            stdout: IO[bytes] | None = self.process.stdout
            assert stdout is not None  # always there with stdout=PIPE
            while len(data := stdout.read(HOP * 4)) == HOP * 4:
                yield np.frombuffer(data, dtype="<f4")
            _ = self.process.wait()
            if time.monotonic() - started < 1:
                time.sleep(1)  # don't spin if the capture can't start

    def _follow_default_output(self) -> None:
        current: str | None = None
        while not self.closed:
            result = subprocess.run(["pactl", "get-default-sink"], capture_output=True, text=True)
            sink = result.stdout.strip()
            if sink and current and sink != current and self.process:
                self.process.terminate()  # chunks() starts it again on the new output
            current = sink or current
            time.sleep(2)

    def close(self) -> None:
        self.closed = True
        if self.process:
            self.process.terminate()


@final
class Spotify:
    """Knows when the Spotify app on this computer changes songs or pauses. Does nothing while it isn't running."""

    NAME = "org.mpris.MediaPlayer2.spotify"
    PATH = "/org/mpris/MediaPlayer2"

    def __init__(self) -> None:
        self.playing = False
        self.track: str | None = None
        self.paused_at = -math.inf
        self.track_changed_at = -math.inf
        self.last_new_song = -math.inf
        self.process: subprocess.Popen[bytes] | None = None
        self.closed = False
        threading.Thread(target=self._follow, daemon=True).start()

    def new_song(self, delay: float) -> bool:
        """True once per song change, when audio that is delayed by this many seconds gets to it."""
        changed_at = self.track_changed_at
        if changed_at == self.last_new_song or time.monotonic() < changed_at + delay:
            return False
        self.last_new_song = changed_at
        return True

    def just_paused(self, delay: float) -> bool:
        """Only true for a moment, because later silence can come from something else that is playing."""
        return not self.playing and time.monotonic() < self.paused_at + delay + SILENCE_HOLD

    def _follow(self) -> None:
        while not self.closed:
            try:
                self.process = subprocess.Popen(
                    ["gdbus", "monitor", "--session", "--dest", self.NAME, "--object-path", self.PATH],
                    stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                )
                stdout: IO[bytes] | None = self.process.stdout
                assert stdout is not None  # always there with stdout=PIPE
                for _ in stdout:  # it prints a line when anything changes, and when Spotify opens or closes
                    self._refresh()
                _ = self.process.wait()
            except FileNotFoundError as error:
                print(f"Can't follow Spotify, {error.filename} is not installed", file=sys.stderr)
                return
            time.sleep(1)

    def _refresh(self) -> None:
        result = subprocess.run(
            ["busctl", "--user", "--auto-start=no", "--json=short", "get-property", self.NAME, self.PATH,
             "org.mpris.MediaPlayer2.Player", "PlaybackStatus", "Metadata"],
            capture_output=True, text=True,
        )
        now = time.monotonic()
        playing, track = False, None
        if result.returncode == 0:
            status, metadata = (json.loads(line)["data"] for line in result.stdout.splitlines())
            playing = status == "Playing"
            track = metadata.get("mpris:trackid", {}).get("data")

        if self.playing and not playing:
            self.paused_at = now
        self.playing = playing
        if track and track != self.track:
            if self.track:  # the first one was already playing before us
                self.track_changed_at = now
            self.track = track

    def close(self) -> None:
        self.closed = True
        if self.process:
            self.process.terminate()


@final
class Strip:
    def __init__(self, host: str, port: int) -> None:
        self.host = host
        self.socket = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.socket.connect((host, port))
        self.turned_on_by_us = False
        self.warned = False

    def _api(self, path: str, body: int | None = None) -> dict[str, object]:
        request = urllib.request.Request(
            f"http://{self.host}/api/{path}",
            data=None if body is None else str(body).encode(),
            headers={"Content-Type": "text/plain"},
        )
        with cast(HTTPResponse, urllib.request.urlopen(request, timeout=5)) as response:
            return cast(dict[str, object], json.load(response))

    def prepare(self) -> None:
        """The strip ignores live colors while it is off, so turn it on first."""
        if self._api("mode")["mode"] != MODE_OFF:
            return
        if self._api("night-mode")["nightMode"]:
            sys.exit("Night mode is on, so the strip stays dark. Turn it off and try again.")
        _ = self._api("mode", MODE_NORMAL)
        self.turned_on_by_us = True

    def show(self, rgbw: RGBW, timeout: int = LIVE_TIMEOUT) -> None:
        try:
            _ = self.socket.send(bytes((DRGBW, timeout, *rgbw)))
        except ConnectionRefusedError:
            if not self.warned:
                print("\nThe strip is online but not listening for live colors. Is the new firmware on it?",
                      file=sys.stderr)
                self.warned = True
        except OSError:
            pass  # WiFi hiccup, the next color is only 17 ms away

    def stop_live(self) -> None:
        """Back to the normal mode right away, instead of after LIVE_TIMEOUT."""
        self.show((0, 0, 0, 0), timeout=0)

    def release(self) -> None:
        self.stop_live()
        if self.turned_on_by_us:
            try:
                _ = self._api("mode", MODE_OFF)
            except OSError as error:
                print(f"Couldn't turn the strip back off: {error}", file=sys.stderr)


def print_preview(hsv: HSV | None, analyzer: Analyzer) -> None:
    if hsv is None:
        text = "(silence)"
    else:
        r, g, b = (round(c * 255) for c in colorsys.hsv_to_rgb(*hsv))
        bar = " " * round(hsv[2] * 40)
        tempo = analyzer.beats.tempo
        bpm = ""
        if analyzer.beats.follow_tempo:
            bpm = f"{tempo.bpm:3.0f} BPM  " if tempo.locked else "  ? BPM  "
        text = (f"{bpm}{analyzer.loudest_hz:5.0f} Hz  hue {hsv[0] * 360:3.0f}  sat {hsv[1] * 100:3.0f}  "
                f"val {hsv[2] * 100:3.0f}  "
                f"{'BEAT' if analyzer.flash > 0.5 else '    '}  \033[48;2;{r};{g};{b}m{bar}\033[0m")
    print(f"\r\033[K{text}", end="", flush=True)


@final
class Args(argparse.Namespace):
    """The command line options and their defaults, filled in by argparse in main()."""

    host: str = "192.168.1.2"
    port: int = 21324
    device: str | None = None
    beats: bool = True
    beats_only: bool = False
    tempo: bool = False
    look_ahead: bool = True
    cycle_hue: bool = False
    preview: bool = False
    dry_run: bool = False
    speaker_latency: float = 0.0
    auto_scale_fft: bool = False


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    _ = parser.add_argument("--host", default=Args.host, help="IP of the strip (default: %(default)s)")
    _ = parser.add_argument("--port", type=int, default=Args.port, help="UDP port of the strip (default: %(default)s)")
    _ = parser.add_argument("--device", help="audio source to use, see 'pactl list short sources' (default: what's playing)")
    _ = parser.add_argument("--beats", action=argparse.BooleanOptionalAction,
                            help="flash and nudge the hue on beats (default: on)")
    _ = parser.add_argument("--tempo", action=argparse.BooleanOptionalAction,
                            help="flash evenly on the song's tempo instead of on every kick (default: off)")
    _ = parser.add_argument("--look-ahead", action=argparse.BooleanOptionalAction,
                            help="use the time from --speaker-latency to tell kicks and bass notes apart, "
                            + "not used with --tempo (default: on)")
    _ = parser.add_argument("--beats-only", action="store_true",
                            help="only flash on beats, ignoring the volume and frequency")
    _ = parser.add_argument("--cycle-hue", action="store_true",
                            help=f"slowly rotate the color of every frequency, once every {HUE_CYCLE_TIME:g} seconds")
    _ = parser.add_argument("--preview", action="store_true", help="also show the color in the terminal")
    _ = parser.add_argument("--dry-run", action="store_true", help="only show the color in the terminal")
    _ = parser.add_argument("--speaker-latency", type=float, default=Args.speaker_latency, metavar="MS",
                            help="how many ms late the speakers play, we subtract our own latency (default: %(default)g)")
    _ = parser.add_argument("--auto-scale-fft", action="store_true",
                            help="use the biggest FFT whose hue is still on time for --speaker-latency, "
                            + "or a smaller one if the normal size is too slow")
    args = parser.parse_args(namespace=Args())
    if not 0 <= args.speaker_latency <= 10_000:
        parser.error("--speaker-latency must be between 0 and 10000 ms")
    if args.beats_only and not args.beats:
        parser.error("--beats-only can't be used with --no-beats")
    if args.beats_only and args.cycle_hue:
        parser.error("--cycle-hue can't be used with --beats-only, which already changes color on every beat")
    if args.auto_scale_fft and args.speaker_latency == 0:
        parser.error("--auto-scale-fft needs --speaker-latency, that's the time it can use")
    if args.auto_scale_fft and args.beats_only:
        parser.error("--auto-scale-fft can't be used with --beats-only, which ignores the frequency")

    # so that `kill` cleans up the same way Ctrl+C does
    _ = signal.signal(signal.SIGTERM, signal.default_int_handler)

    # The hue is slower than the brightness, so it gets its own shorter delay to have both match the speakers
    # Same for the kicks, if there is enough time to look ahead
    delay = hue_delay = kick_delay = 0.0
    look_ahead = False
    fft_size = FFT_SIZE
    if args.speaker_latency > 0:
        speaker_latency = args.speaker_latency / 1000
        own_latency = CAPTURE_LATENCY + reaction_time(args.beats, args.beats_only, args.tempo) + NETWORK_LATENCY
        delay = max(speaker_latency - own_latency, 0.0)
        print(f"Matching speakers that are {args.speaker_latency:.0f} ms late:")
        print(f"  brightness is already about {own_latency * 1000:.0f} ms late, adding {delay * 1000:.0f} ms")
        if args.beats and args.look_ahead and not args.tempo:
            own_latency = CAPTURE_LATENCY + look_ahead_reaction_time() + NETWORK_LATENCY
            look_ahead = speaker_latency >= own_latency
            if look_ahead:
                kick_delay = speaker_latency - own_latency
                print(f"  kicks are found after {own_latency * 1000:.0f} ms, adding {kick_delay * 1000:.0f} ms")
            else:
                print(f"  that's too short to look ahead for kicks, which needs {own_latency * 1000:.0f} ms")
        if not args.beats_only:  # there the hue only changes on beats
            if args.auto_scale_fft:
                fft_size = biggest_fft_size(speaker_latency - CAPTURE_LATENCY - NETWORK_LATENCY)
                print(f"  FFT size is {fft_size}, normally {FFT_SIZE}")
            own_latency = CAPTURE_LATENCY + hue_reaction_time(fft_size) + NETWORK_LATENCY
            hue_delay = max(speaker_latency - own_latency, 0.0)
            print(f"  hue is already about {own_latency * 1000:.0f} ms late, adding {hue_delay * 1000:.0f} ms")

    strip = None
    if not args.dry_run:
        strip = Strip(args.host, args.port)
        try:
            strip.prepare()
        except OSError as error:
            sys.exit(f"Can't reach the strip at {args.host}: {error}")

    audio = SystemAudio(args.device)
    spotify = Spotify()
    analyzer = Analyzer(detect_beats=args.beats, beats_only=args.beats_only, cycle_hue=args.cycle_hue,
                        fft_size=fft_size, follow_tempo=args.tempo, look_ahead=look_ahead)
    live = False
    print("Listening, press Ctrl+C to stop")
    try:
        chunks, hue_chunks, kick_chunks = itertools.tee(audio.chunks(), 3)
        for chunk, hue_chunk, kick_chunk in zip(delayed(chunks, delay), delayed(hue_chunks, hue_delay),
                                                delayed(kick_chunks, kick_delay)):
            if spotify.new_song(delay):
                analyzer.new_song()
            hsv = analyzer.update(chunk, hue_chunk, kick_chunk,
                                  PAUSE_HOLD if spotify.just_paused(delay) else SILENCE_HOLD)
            if strip and hsv:
                strip.show(to_rgbw(*hsv))
            elif strip and live:
                strip.stop_live()
            live = hsv is not None
            if args.preview or args.dry_run:
                print_preview(hsv, analyzer)
    except KeyboardInterrupt:
        print()
    finally:
        audio.close()
        spotify.close()
        if strip:
            strip.release()


if __name__ == "__main__":
    main()
