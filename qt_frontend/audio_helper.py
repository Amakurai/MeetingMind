"""Native Windows 16kHz PCM microphone capture and timestamp-seekable audio player.

Uses PyQt6.QtMultimedia when installed, and seamlessly falls back to built-in Windows WinMM
(`winmm.dll` waveIn + MCI) with zero third-party binary dependencies so both Anaconda and
lean PyInstaller builds work reliably out of the box.
"""

from __future__ import annotations

import ctypes
import io
import math
import os
import struct
import sys
import tempfile
import threading
import time
import wave
from pathlib import Path
from typing import Optional

import httpx
from PyQt6.QtCore import QObject, Qt, QTimer, QUrl, pyqtSignal
from PyQt6.QtWidgets import QHBoxLayout, QLabel, QWidget
from qfluentwidgets import (
    CardWidget,
    ComboBox,
    FluentIcon as FIF,
    PrimaryToolButton,
    Slider,
)

from qt_frontend.theme import format_seconds, ui_font

TARGET_SAMPLE_RATE = 16000

try:
    from PyQt6.QtMultimedia import (
        QAudioFormat,
        QAudioOutput,
        QAudioSource,
        QMediaDevices,
        QMediaPlayer,
    )

    HAS_QT_MULTIMEDIA = True
except ImportError:
    HAS_QT_MULTIMEDIA = False


def pcm16_to_wav_bytes(pcm_bytes: bytes, sample_rate: int = TARGET_SAMPLE_RATE) -> bytes:
    """Wrap raw mono 16-bit little-endian PCM bytes in a standard RIFF WAV container."""
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm_bytes)
    return buf.getvalue()


def compute_pcm16_rms(pcm_bytes: bytes) -> float:
    count = len(pcm_bytes) // 2
    if count <= 0:
        return 0.0
    samples = struct.unpack(f"<{count}h", pcm_bytes[: count * 2])
    return math.sqrt(sum(s * s for s in samples) / count)


# ---------------------------------------------------------------------------
# Windows Native WinMM (winmm.dll) 16kHz PCM Capture Backend
# ---------------------------------------------------------------------------
class _WAVEFORMATEX(ctypes.Structure):
    _fields_ = [
        ("wFormatTag", ctypes.c_ushort),
        ("nChannels", ctypes.c_ushort),
        ("nSamplesPerSec", ctypes.c_uint),
        ("nAvgBytesPerSec", ctypes.c_uint),
        ("nBlockAlign", ctypes.c_ushort),
        ("wBitsPerSample", ctypes.c_ushort),
        ("cbSize", ctypes.c_ushort),
    ]


class _WAVEHDR(ctypes.Structure):
    _fields_ = [
        ("lpData", ctypes.c_void_p),
        ("dwBufferLength", ctypes.c_uint),
        ("dwBytesRecorded", ctypes.c_uint),
        ("dwUser", ctypes.c_size_t),
        ("dwFlags", ctypes.c_uint),
        ("dwLoops", ctypes.c_uint),
        ("lpNext", ctypes.c_void_p),
        ("reserved", ctypes.c_size_t),
    ]


_WHDR_DONE = 0x00000001
_WAVE_MAPPER = 0xFFFFFFFF


class _WinMMRecorderThread(threading.Thread):
    """Lightweight daemon thread capturing exact 16kHz 16-bit mono PCM via winmm.dll waveIn."""

    def __init__(self, on_pcm, on_error) -> None:
        super().__init__(daemon=True, name="meetingmind-winmm-rec")
        self._on_pcm = on_pcm
        self._on_error = on_error
        self._stop_event = threading.Event()
        self.started_ok = threading.Event()
        self.start_failed_msg: str | None = None

    def stop(self) -> None:
        self._stop_event.set()

    def run(self) -> None:
        if sys.platform != "win32":
            self.start_failed_msg = "当前平台不支持 WinMM 录音。"
            self.started_ok.set()
            return
        winmm = ctypes.windll.winmm
        if winmm.waveInGetNumDevs() <= 0:
            self.start_failed_msg = "未检测到可用麦克风输入设备，请检查 Windows 音频设置。"
            self.started_ok.set()
            return

        wfx = _WAVEFORMATEX(
            wFormatTag=1,  # WAVE_FORMAT_PCM
            nChannels=1,
            nSamplesPerSec=TARGET_SAMPLE_RATE,
            nAvgBytesPerSec=TARGET_SAMPLE_RATE * 2,
            nBlockAlign=2,
            wBitsPerSample=16,
            cbSize=0,
        )
        hwi = ctypes.c_void_p()
        res = winmm.waveInOpen(
            ctypes.byref(hwi),
            _WAVE_MAPPER,
            ctypes.byref(wfx),
            0,
            0,
            0,
        )
        if res != 0:
            self.start_failed_msg = f"无法打开麦克风设备 (WinMM 错误码 {res})。"
            self.started_ok.set()
            return

        chunk_bytes = TARGET_SAMPLE_RATE * 2 // 5  # 200ms per buffer
        num_bufs = 4
        raw_bufs = [ctypes.create_string_buffer(chunk_bytes) for _ in range(num_bufs)]
        hdrs = [_WAVEHDR() for _ in range(num_bufs)]
        for i in range(num_bufs):
            hdrs[i].lpData = ctypes.addressof(raw_bufs[i])
            hdrs[i].dwBufferLength = chunk_bytes
            winmm.waveInPrepareHeader(hwi, ctypes.byref(hdrs[i]), ctypes.sizeof(_WAVEHDR))
            winmm.waveInAddBuffer(hwi, ctypes.byref(hdrs[i]), ctypes.sizeof(_WAVEHDR))

        res = winmm.waveInStart(hwi)
        if res != 0:
            for i in range(num_bufs):
                winmm.waveInUnprepareHeader(hwi, ctypes.byref(hdrs[i]), ctypes.sizeof(_WAVEHDR))
            winmm.waveInClose(hwi)
            self.start_failed_msg = f"启动录音流失败 (WinMM 错误码 {res})。"
            self.started_ok.set()
            return

        self.started_ok.set()
        head = 0
        try:
            while not self._stop_event.is_set():
                # WinMM fills this ring in submission order. Iterating from zero
                # after each wrap could swap adjacent frames if multiple are ready.
                if not hdrs[head].dwFlags & _WHDR_DONE:
                    time.sleep(0.03)
                    continue
                nbytes = int(hdrs[head].dwBytesRecorded)
                if nbytes > 0:
                    self._on_pcm(raw_bufs[head].raw[:nbytes])
                hdrs[head].dwBytesRecorded = 0
                hdrs[head].dwFlags &= ~_WHDR_DONE
                winmm.waveInAddBuffer(hwi, ctypes.byref(hdrs[head]), ctypes.sizeof(_WAVEHDR))
                head = (head + 1) % num_bufs
        except Exception as exc:
            self._on_error(str(exc))
        finally:
            try:
                winmm.waveInStop(hwi)
                winmm.waveInReset(hwi)
                for offset in range(num_bufs):
                    i = (head + offset) % num_bufs
                    nbytes = int(hdrs[i].dwBytesRecorded)
                    if nbytes > 0:
                        self._on_pcm(raw_bufs[i].raw[:nbytes])
                    winmm.waveInUnprepareHeader(hwi, ctypes.byref(hdrs[i]), ctypes.sizeof(_WAVEHDR))
                winmm.waveInClose(hwi)
            except Exception:
                pass


class WavMicRecorder(QObject):
    """Native Windows 16kHz mono PCM recorder supporting full recording and pause-aware live chunks."""

    chunk_ready = pyqtSignal(bytes, float)  # (wav_bytes, offset_sec)
    elapsed_changed = pyqtSignal(int)
    error_occurred = pyqtSignal(str)

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._lock = threading.Lock()
        self._buffer = bytearray()
        self._thread: _WinMMRecorderThread | None = None
        self._chunk_mode = False
        self._elapsed_sec = 0.0
        self._rms_threshold = 180.0
        self._ticks = 0

        self._chunk_timer = QTimer(self)
        self._chunk_timer.timeout.connect(self._poll_live_audio)
        self._target_sec = 4.0

        self._sec_timer = QTimer(self)
        self._sec_timer.setInterval(1000)
        self._sec_timer.timeout.connect(self._on_tick_second)

    @staticmethod
    def has_microphone() -> bool:
        if sys.platform == "win32":
            try:
                return int(ctypes.windll.winmm.waveInGetNumDevs()) > 0
            except Exception:
                return False
        if HAS_QT_MULTIMEDIA:
            try:
                return not QMediaDevices.defaultAudioInput().isNull()
            except Exception:
                return False
        return False

    @property
    def is_recording(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def _append_pcm(self, data: bytes) -> None:
        with self._lock:
            self._buffer.extend(data)

    def _start_capture(self, *, chunk_mode: bool, chunk_sec: float = 4.0, rms_threshold: float = 180.0) -> bool:
        if self.is_recording:
            return False
        with self._lock:
            self._buffer.clear()
        self._chunk_mode = chunk_mode
        self._elapsed_sec = 0.0
        self._rms_threshold = rms_threshold
        self._ticks = 0

        t = _WinMMRecorderThread(self._append_pcm, lambda msg: self.error_occurred.emit(msg))
        t.start()
        if not t.started_ok.wait(timeout=2.5):
            t.stop()
            self.error_occurred.emit("麦克风没有响应，请检查输入设备。")
            return False
        if t.start_failed_msg:
            self.error_occurred.emit(t.start_failed_msg)
            return False

        self._thread = t
        self._sec_timer.start()
        if chunk_mode:
            self._target_sec = max(1.5, chunk_sec)
            self._chunk_timer.start(150)
        return True

    def start_full_recording(self) -> bool:
        return self._start_capture(chunk_mode=False)

    def start_chunk_stream(self, chunk_sec: float = 4.0, rms_threshold: float = 180.0) -> bool:
        return self._start_capture(chunk_mode=True, chunk_sec=chunk_sec, rms_threshold=rms_threshold)

    def _on_tick_second(self) -> None:
        self._ticks += 1
        self.elapsed_changed.emit(self._ticks)

    def _drain_pcm16k(self) -> bytes:
        with self._lock:
            raw = bytes(self._buffer)
            self._buffer.clear()
        return raw

    def _poll_live_audio(self) -> None:
        # Wait for a pause around the target length so words at a timer
        # boundary stay together. Cap latency when the speaker never pauses.
        bytes_per_second = TARGET_SAMPLE_RATE * 2
        with self._lock:
            duration = len(self._buffer) / bytes_per_second
            if duration < self._target_sec * 0.55:
                return
            quiet_seconds = 0.55 if duration < self._target_sec else 0.32
            tail = bytes(self._buffer[-int(quiet_seconds * bytes_per_second):])
        if duration >= self._target_sec * 1.45 or compute_pcm16_rms(tail) < self._rms_threshold:
            self._flush_chunk()

    def _flush_chunk(self) -> None:
        pcm = self._drain_pcm16k()
        if not pcm:
            return
        dur = (len(pcm) / 2.0) / TARGET_SAMPLE_RATE
        offset = self._elapsed_sec
        self._elapsed_sec += dur
        if dur < 0.35:
            return
        if compute_pcm16_rms(pcm) < self._rms_threshold:
            return
        self.chunk_ready.emit(pcm16_to_wav_bytes(pcm, TARGET_SAMPLE_RATE), round(offset, 2))

    def stop_full_recording(self) -> bytes:
        self._stop_thread()
        pcm = self._drain_pcm16k()
        if len(pcm) < 800:
            return b""
        return pcm16_to_wav_bytes(pcm, TARGET_SAMPLE_RATE)

    def stop_chunk_stream(self) -> None:
        was_chunk = self._chunk_mode and self.is_recording
        self._stop_thread()
        if was_chunk:
            self._flush_chunk()
        else:
            self._drain_pcm16k()

    def _stop_thread(self) -> None:
        self._chunk_timer.stop()
        self._sec_timer.stop()
        if self._thread is not None:
            self._thread.stop()
            self._thread.join(timeout=1.5)
            self._thread = None


# ---------------------------------------------------------------------------
# Windows Native WinMM MCI Audio Player Fallback (when QtMultimedia absent)
# ---------------------------------------------------------------------------
def _mci_send(cmd: str) -> tuple[int, str]:
    if sys.platform != "win32":
        return 1, ""
    buf = ctypes.create_unicode_buffer(512)
    err = ctypes.windll.winmm.mciSendStringW(cmd, buf, 511, 0)
    return int(err), buf.value


class _MciAudioBackend(QObject):
    """Lightweight WinMM MCI player supporting WAV/MP3 seek, play, pause, speed & position polling."""

    position_changed = pyqtSignal(int)
    duration_changed = pyqtSignal(int)
    playing_changed = pyqtSignal(bool)
    load_failed = pyqtSignal(str)
    _file_ready = pyqtSignal(str, int)

    _counter = 0

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        _MciAudioBackend._counter += 1
        self._alias = f"mm_audio_{os.getpid()}_{_MciAudioBackend._counter}"
        self._generation = 0
        self._temp_file: Path | None = None
        self._is_open = False
        self._is_playing = False
        self._duration_ms = 0
        self._rate = 1.0
        self._pending_seek_ms: int | None = None

        self._poll = QTimer(self)
        self._poll.setInterval(250)
        self._poll.timeout.connect(self._tick_poll)
        self._file_ready.connect(self._open_local_file)

    def load_url(self, url: str) -> None:
        self.stop_and_close()
        if not url:
            return
        generation = self._generation

        def _download() -> None:
            try:
                with httpx.Client(timeout=30.0, trust_env=False) as client:
                    resp = client.get(url)
                    resp.raise_for_status()
                    ctype = resp.headers.get("content-type", "").lower()
                    ext = ".mp3" if "mpeg" in ctype or "mp3" in ctype else ".wav"
                    fd, tmp_name = tempfile.mkstemp(prefix="mm_play_", suffix=ext)
                    os.close(fd)
                    Path(tmp_name).write_bytes(resp.content)
                if generation != self._generation:
                    Path(tmp_name).unlink(missing_ok=True)
                    return
                self._file_ready.emit(tmp_name, generation)
            except Exception as exc:
                if generation == self._generation:
                    self.load_failed.emit(str(exc))

        threading.Thread(target=_download, daemon=True).start()

    def _open_local_file(self, path_str: str, generation: int) -> None:
        if generation != self._generation:
            Path(path_str).unlink(missing_ok=True)
            return
        self._close_mci()
        self._cleanup_temp()
        self._temp_file = Path(path_str)
        err, _ = _mci_send(f'open "{path_str}" type mpegvideo alias {self._alias}')
        if err != 0:
            err, _ = _mci_send(f'open "{path_str}" alias {self._alias}')
        if err != 0:
            self.load_failed.emit("当前系统解码器暂不支持直接播放该音频格式")
            return
        self._is_open = True
        _mci_send(f"set {self._alias} time format milliseconds")
        err_l, val = _mci_send(f"status {self._alias} length")
        if err_l == 0 and val.isdigit():
            self._duration_ms = int(val)
            self.duration_changed.emit(self._duration_ms)
        if self._pending_seek_ms is not None:
            ms = self._pending_seek_ms
            self._pending_seek_ms = None
            self.seek_and_play(ms)

    def play(self) -> None:
        if not self._is_open:
            return
        err_p, pos_str = _mci_send(f"status {self._alias} position")
        cur_ms = int(pos_str) if err_p == 0 and pos_str.isdigit() else 0
        if self._duration_ms > 0 and cur_ms >= max(0, self._duration_ms - 150):
            _mci_send(f"play {self._alias} from 0")
            self.position_changed.emit(0)
        else:
            _mci_send(f"play {self._alias}")
        self._is_playing = True
        self._poll.start()
        self.playing_changed.emit(True)

    def pause(self) -> None:
        if not self._is_open:
            return
        _mci_send(f"pause {self._alias}")
        self._is_playing = False
        self._poll.stop()
        self.playing_changed.emit(False)

    def toggle_play(self) -> None:
        if self._is_playing:
            self.pause()
        else:
            self.play()

    def set_position(self, ms: int) -> None:
        if not self._is_open:
            self._pending_seek_ms = ms
            return
        ms = max(0, min(ms, self._duration_ms)) if self._duration_ms > 0 else max(0, ms)
        if self._is_playing:
            _mci_send(f"play {self._alias} from {ms}")
        else:
            _mci_send(f"seek {self._alias} to {ms}")
        self.position_changed.emit(ms)

    def seek_and_play(self, ms: int) -> None:
        if not self._is_open:
            self._pending_seek_ms = ms
            return
        ms = max(0, min(ms, max(0, self._duration_ms - 80))) if self._duration_ms > 0 else max(0, ms)
        _mci_send(f"play {self._alias} from {ms}")
        self._is_playing = True
        self._poll.start()
        self.position_changed.emit(ms)
        self.playing_changed.emit(True)

    def set_rate(self, rate: float) -> None:
        self._rate = rate
        if self._is_open:
            _mci_send(f"set {self._alias} speed {int(round(rate * 1000))}")

    def _tick_poll(self) -> None:
        if not self._is_open:
            self._poll.stop()
            return
        err_p, pos_str = _mci_send(f"status {self._alias} position")
        if err_p == 0 and pos_str.isdigit():
            self.position_changed.emit(int(pos_str))
        err_m, mode = _mci_send(f"status {self._alias} mode")
        if err_m == 0 and mode.lower() not in ("playing", "seeking"):
            self._is_playing = False
            self._poll.stop()
            self.playing_changed.emit(False)

    def _close_mci(self) -> None:
        self._poll.stop()
        if self._is_open:
            _mci_send(f"stop {self._alias}")
            _mci_send(f"close {self._alias}")
            self._is_open = False
        self._is_playing = False
        self.playing_changed.emit(False)

    def _cleanup_temp(self) -> None:
        if self._temp_file is not None:
            try:
                self._temp_file.unlink(missing_ok=True)
            except Exception:
                pass
            self._temp_file = None

    def stop_and_close(self) -> None:
        self._generation += 1
        self._pending_seek_ms = None
        self._close_mci()
        self._cleanup_temp()


class AudioPlayerBar(CardWidget):
    """Compact Windows 11 Fluent audio player bar with millisecond timestamp seek & playback speed."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._duration_ms = 0
        self._seeking = False
        self._pending_seek_ms: int | None = None
        self._audio_url = ""
        self._position_ms = 0

        self._qt_player = None
        self._mci_player: _MciAudioBackend | None = None

        layout = QHBoxLayout(self)
        layout.setContentsMargins(12, 8, 12, 8)
        layout.setSpacing(10)

        self.play_btn = PrimaryToolButton(FIF.PLAY, self)
        self.play_btn.setFixedSize(32, 32)
        self.play_btn.setToolTip("播放 / 暂停会议录音")
        self.play_btn.clicked.connect(self.toggle_play)

        self.time_label = QLabel("00:00 / 00:00", self)
        self.time_label.setObjectName("KpiTitle")
        self.time_label.setFont(ui_font(9, mono=True))
        self.time_label.setMinimumWidth(96)

        self.slider = Slider(Qt.Orientation.Horizontal, self)
        self.slider.setRange(0, 0)
        self.slider.sliderPressed.connect(self._on_slider_pressed)
        self.slider.sliderReleased.connect(self._on_slider_released)
        self.slider.sliderMoved.connect(self._on_slider_moved)
        if hasattr(self.slider, "clicked"):
            self.slider.clicked.connect(self._on_slider_clicked)

        self.speed_combo = ComboBox(self)
        self.speed_combo.addItems(["1.0x", "1.25x", "1.5x", "2.0x"])
        self.speed_combo.setFixedWidth(74)
        self.speed_combo.currentTextChanged.connect(self._on_speed_changed)

        self.status_hint = QLabel("未关联录音", self)
        self.status_hint.setObjectName("MutedHint")

        layout.addWidget(self.play_btn)
        layout.addWidget(self.time_label)
        layout.addWidget(self.slider, 1)
        layout.addWidget(self.speed_combo)
        layout.addWidget(self.status_hint)

        self._media_devices = None
        if HAS_QT_MULTIMEDIA:
            player = QMediaPlayer(self)
            if player.isAvailable():
                self._qt_player = player
                self._media_devices = QMediaDevices(self)
                self._audio_output = QAudioOutput(QMediaDevices.defaultAudioOutput(), self)
                self._audio_output.setVolume(1.0)
                self._qt_player.setAudioOutput(self._audio_output)
                self._media_devices.audioOutputsChanged.connect(self._sync_audio_output_device)
                self._qt_player.positionChanged.connect(self._on_position_changed)
                self._qt_player.durationChanged.connect(self._on_duration_changed)
                self._qt_player.playbackStateChanged.connect(self._on_qt_state_changed)
                self._qt_player.mediaStatusChanged.connect(self._on_qt_media_status)
                self._qt_player.errorOccurred.connect(self._on_qt_error)
            else:
                player.deleteLater()
        if self._qt_player is None:
            self._init_mci_fallback()

        self.set_enabled_state(False)

    def _init_mci_fallback(self) -> None:
        if self._mci_player is not None:
            return
        self._mci_player = _MciAudioBackend(self)
        self._mci_player.position_changed.connect(self._on_position_changed)
        self._mci_player.duration_changed.connect(self._on_duration_changed)
        self._mci_player.playing_changed.connect(
            lambda playing: self.play_btn.setIcon(FIF.PAUSE if playing else FIF.PLAY)
        )
        self._mci_player.load_failed.connect(lambda msg: self.status_hint.setText(msg[:40]))

    def _sync_audio_output_device(self) -> None:
        if not HAS_QT_MULTIMEDIA or self._qt_player is None or not hasattr(self, "_audio_output"):
            return
        default_dev = QMediaDevices.defaultAudioOutput()
        if not default_dev.isNull() and self._audio_output.device() != default_dev:
            self._audio_output.setDevice(default_dev)

    def _on_qt_error(self, _error, error_string: str) -> None:
        if not self._audio_url or self._mci_player is not None:
            if error_string:
                self.status_hint.setText(f"播放异常：{error_string[:32]}")
            return
        # Transparently fall back to WinMM MCI local download when QtMultimedia fails.
        if self._qt_player is not None:
            try:
                self._qt_player.stop()
                self._qt_player.setSource(QUrl())
            except Exception:
                pass
            self._qt_player = None
        self._init_mci_fallback()
        if self._mci_player is not None:
            self._mci_player.load_url(self._audio_url)

    def set_enabled_state(self, has_audio: bool, hint: str = "") -> None:
        self.play_btn.setEnabled(has_audio)
        self.slider.setEnabled(has_audio)
        self.speed_combo.setEnabled(has_audio)
        self.status_hint.setText(hint or ("录音已就绪" if has_audio else "未关联录音"))

    def load_audio(self, url: str | None, duration_sec: float | None = None, label: str = "") -> None:
        self.stop()
        self._pending_seek_ms = None
        self._position_ms = 0
        self._duration_ms = 0
        self.slider.setValue(0)
        if self._qt_player is not None:
            self._qt_player.setSource(QUrl())
        if not url:
            self._audio_url = ""
            self._duration_ms = 0
            self.slider.setRange(0, 0)
            self.time_label.setText("00:00 / 00:00")
            self.set_enabled_state(False, "未关联录音")
            return
        self._audio_url = url
        if self._qt_player is not None:
            self._qt_player.setSource(QUrl(url))
        elif self._mci_player is not None:
            self._mci_player.load_url(url)
        if duration_sec and duration_sec > 0:
            self._duration_ms = int(duration_sec * 1000)
            self.slider.setRange(0, self._duration_ms)
            self.time_label.setText(f"00:00 / {format_seconds(duration_sec)}")
        self.set_enabled_state(True, label or "点击转写时间戳即可定位播放")

    def toggle_play(self) -> None:
        if not self._audio_url:
            return
        if self._qt_player is not None:
            if self._qt_player.playbackState() == QMediaPlayer.PlaybackState.PlayingState:
                self._qt_player.pause()
            else:
                self._sync_audio_output_device()
                dur = self._qt_player.duration() or self._duration_ms
                at_end = (
                    self._qt_player.mediaStatus() == QMediaPlayer.MediaStatus.EndOfMedia
                    or (dur > 0 and self._qt_player.position() >= max(0, dur - 150))
                )
                if at_end:
                    self._qt_player.setPosition(0)
                self._qt_player.play()
        elif self._mci_player is not None:
            self._mci_player.toggle_play()

    def seek_and_play(self, seconds: float) -> bool:
        if not self._audio_url:
            return False
        ms = max(0, int(seconds * 1000))
        if self._duration_ms > 0:
            ms = min(ms, max(0, self._duration_ms - 100))
        if self._qt_player is not None:
            self._sync_audio_output_device()
            self._pending_seek_ms = None if self._qt_player.isSeekable() else ms
            self._qt_player.setPosition(ms)
            self._qt_player.play()
        elif self._mci_player is not None:
            self._mci_player.seek_and_play(ms)
        return True

    def stop(self) -> None:
        try:
            if self._qt_player is not None:
                self._qt_player.stop()
            elif self._mci_player is not None:
                self._mci_player.stop_and_close()
        except Exception:
            pass
        self.play_btn.setIcon(FIF.PLAY)

    def _on_qt_media_status(self, status) -> None:
        if (
            self._qt_player is not None
            and status in (QMediaPlayer.MediaStatus.LoadedMedia, QMediaPlayer.MediaStatus.BufferedMedia)
            and self._pending_seek_ms is not None
        ):
            ms = self._pending_seek_ms
            self._pending_seek_ms = None
            self._qt_player.setPosition(ms)

    def _on_qt_state_changed(self, state) -> None:
        self.play_btn.setIcon(
            FIF.PAUSE if state == QMediaPlayer.PlaybackState.PlayingState else FIF.PLAY
        )

    def _on_position_changed(self, pos_ms: int) -> None:
        self._position_ms = pos_ms
        if not self._seeking:
            self.slider.setValue(pos_ms)
        self.time_label.setText(
            f"{format_seconds(pos_ms / 1000.0)} / {format_seconds(self._duration_ms / 1000.0)}"
        )

    def _on_duration_changed(self, dur_ms: int) -> None:
        if dur_ms > 0:
            self._duration_ms = dur_ms
            self.slider.setRange(0, dur_ms)
            self.time_label.setText(
                f"{format_seconds(self._position_ms / 1000.0)} / {format_seconds(dur_ms / 1000.0)}"
            )

    def _on_slider_pressed(self) -> None:
        self._seeking = True

    def _on_slider_released(self) -> None:
        self._seeking = False
        self._seek_to_ms(self.slider.value())

    def _on_slider_clicked(self, pos_ms: int) -> None:
        self._seeking = False
        self._seek_to_ms(pos_ms)

    def _seek_to_ms(self, val: int) -> None:
        self._position_ms = val
        self.time_label.setText(
            f"{format_seconds(val / 1000.0)} / {format_seconds(self._duration_ms / 1000.0)}"
        )
        if self._qt_player is not None:
            self._qt_player.setPosition(val)
        elif self._mci_player is not None:
            self._mci_player.set_position(val)

    def _on_slider_moved(self, pos_ms: int) -> None:
        self.time_label.setText(
            f"{format_seconds(pos_ms / 1000.0)} / {format_seconds(self._duration_ms / 1000.0)}"
        )

    def _on_speed_changed(self, text: str) -> None:
        try:
            rate = float(text.replace("x", "").strip())
            if self._qt_player is not None:
                self._qt_player.setPlaybackRate(rate)
            elif self._mci_player is not None:
                self._mci_player.set_rate(rate)
        except Exception:
            pass
