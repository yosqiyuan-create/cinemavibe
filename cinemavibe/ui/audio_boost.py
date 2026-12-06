"""再生の音量（100% を超える増幅）。

Qt の再生部の音量は 100%（1.0）までしか上がらない。100% を超える時は、再生部が出す音（QAudioBufferOutput で
受け取る、再生に合わせて出てくる音のデータ）に倍率を掛けて、別の出口（QAudioSink）から鳴らす。
その間、再生部の元の出口は消音にする（時刻の進み方は今まで通り再生部が決める）。
100% 以下の時は、今まで通り再生部の音量だけで鳴らす。大きな音で音が割れる（振り切れる）ことはあり得る。
"""
from __future__ import annotations

import numpy as np
from PySide6.QtCore import QObject
from PySide6.QtMultimedia import QAudioBufferOutput, QAudioFormat, QAudioSink, QMediaDevices

from ..logbus import log

MAX_VOLUME = 2.0          # 音量の上限（200%）
SINK_BUFFER_S = 0.12      # 増幅して鳴らす出口のため（短いほど遅れが小さい）


def amplify(data: bytes, sample_format, gain: float) -> bytes:
    """音のデータに倍率を掛ける（振り切れる所は上限で止める）。"""
    if gain == 1.0 or not data:
        return bytes(data)
    if sample_format == QAudioFormat.SampleFormat.Float:
        a = np.frombuffer(data, dtype=np.float32) * gain
        return np.clip(a, -1.0, 1.0).astype(np.float32).tobytes()
    if sample_format == QAudioFormat.SampleFormat.Int16:
        a = np.frombuffer(data, dtype=np.int16).astype(np.float32) * gain
        return np.clip(a, -32768, 32767).astype(np.int16).tobytes()
    if sample_format == QAudioFormat.SampleFormat.Int32:
        a = np.frombuffer(data, dtype=np.int32).astype(np.float64) * gain
        return np.clip(a, -2147483648, 2147483647).astype(np.int32).tobytes()
    if sample_format == QAudioFormat.SampleFormat.UInt8:
        a = (np.frombuffer(data, dtype=np.uint8).astype(np.float32) - 128.0) * gain + 128.0
        return np.clip(a, 0, 255).astype(np.uint8).tobytes()
    return bytes(data)


class AudioBooster(QObject):
    def __init__(self, player, audio_output, parent=None):
        super().__init__(parent)
        self.player = player
        self.out = audio_output
        self.buf_out = QAudioBufferOutput(self)
        self.buf_out.audioBufferReceived.connect(self._on_buffer)
        # 付けたままにする（再生中に外すと Qt が後で落ちるため。増幅しない時は受け取った音を使わない）
        self.player.setAudioBufferOutput(self.buf_out)
        self.volume = 1.0
        self.boosting = False
        self.sink: QAudioSink | None = None
        self.io = None
        self._fmt_key = None

    # ---------------------------------------------------------------- 音量
    def set_volume(self, v: float):
        """0〜MAX_VOLUME（1.0 = 100%）。"""
        v = max(0.0, min(MAX_VOLUME, float(v)))
        self.volume = v
        if v <= 1.0:
            if self.boosting:
                self._stop_boost()
            self.out.setVolume(v)
        else:
            self.out.setVolume(1.0)
            if not self.boosting:
                self._start_boost()

    def gain(self) -> float:
        return self.volume if self.boosting else 1.0

    def _start_boost(self):
        self.boosting = True
        self.out.setMuted(True)  # 元の出口は消音（増幅した音を別の出口で鳴らす）
        log.info("音量", f"音量 {round(self.volume * 100)}%: 増幅して鳴らします")

    def _stop_boost(self):
        self.boosting = False
        self._close_sink()
        self.out.setMuted(False)

    def _close_sink(self):
        if self.sink is not None:
            try:
                self.sink.stop()
            except Exception:  # noqa: BLE001
                pass
            self.sink.deleteLater()
        self.sink, self.io, self._fmt_key = None, None, None

    def close(self):
        if self.boosting:
            self._stop_boost()

    # ---------------------------------------------------------------- 音のデータ
    def _on_buffer(self, buf):
        if not self.boosting or not buf.isValid() or buf.byteCount() == 0:
            return
        fmt = buf.format()
        key = (fmt.sampleFormat(), fmt.sampleRate(), fmt.channelCount())
        try:
            if self.sink is None or key != self._fmt_key:
                self._close_sink()
                self.sink = QAudioSink(QMediaDevices.defaultAudioOutput(), fmt, self)
                self.sink.setBufferSize(max(4096, int(fmt.bytesForDuration(int(SINK_BUFFER_S * 1e6)))))
                self.io = self.sink.start()
                self._fmt_key = key
            if self.io is None:
                return
            data = amplify(bytes(buf.constData()), fmt.sampleFormat(), self.volume)
            free = self.sink.bytesFree()
            if free < len(data):  # 遅れが溜まらないよう、入らない分は捨てる
                frame = max(1, fmt.bytesPerFrame())
                data = data[:free // frame * frame]
            if data:
                self.io.write(data)
        except Exception as ex:  # noqa: BLE001 増幅に失敗しても再生は止めない（100% で鳴らす）
            log.error("音量", f"増幅して鳴らせませんでした。100% で鳴らします: {ex!r}")
            self._stop_boost()
            self.out.setVolume(1.0)
