"""映像の表示部: 2D / 3D（SBS・上下）の表示切り替え、黒帯を消す拡大表示、字幕の安全な位置への描画。"""
from __future__ import annotations

from PySide6.QtCore import QIODevice, QRectF, QSizeF, Qt, QTimer
from PySide6.QtGui import QBrush, QColor, QImage, QPainter, QPixmap, QTransform
from PySide6.QtMultimediaWidgets import QGraphicsVideoItem
from PySide6.QtWidgets import (QFrame, QGraphicsRectItem, QGraphicsScene, QGraphicsView, QLabel,
                               QSizePolicy)

# 3D の表示方法
STEREO_PASS = "pass"   # そのまま（3D テレビ・VR プレーヤー・プロジェクターが立体にする）
STEREO_LEFT = "left"   # 左目の絵だけを 2D として表示（立体に対応しない画面用）


class IsoDevice(QIODevice):
    """ISO 内のタイトル（つないだ VOB / m2ts）を Qt の再生部に渡すための入れ物。"""

    def __init__(self, reader):
        super().__init__()
        self.reader = reader

    def isSequential(self):
        return False

    def size(self):
        return self.reader.length

    def seek(self, pos):
        super().seek(pos)
        self.reader.seek(pos)
        return True

    def readData(self, maxlen):
        self.reader.seek(self.pos())
        return self.reader.read(maxlen)

    def writeData(self, data):
        return -1

    def bytesAvailable(self):
        return self.reader.length - self.pos() + super().bytesAvailable()

    def close(self):
        try:
            self.reader.close()
        finally:
            super().close()


class VideoView(QGraphicsView):
    def __init__(self, on_double=None):
        super().__init__()
        self._on_double = on_double
        self.setFrameShape(QFrame.NoFrame)
        self.setBackgroundBrush(QBrush(QColor("black")))
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setRenderHint(QPainter.SmoothPixmapTransform)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.scene_ = QGraphicsScene(self)
        self.setScene(self.scene_)
        self.clip = QGraphicsRectItem()
        self.clip.setFlag(QGraphicsRectItem.ItemClipsChildrenToShape, True)
        self.clip.setPen(Qt.NoPen)
        self.scene_.addItem(self.clip)
        self.item = QGraphicsVideoItem(self.clip)
        self.item.setAspectRatioMode(Qt.IgnoreAspectRatio)
        self.item.nativeSizeChanged.connect(lambda _: self.relayout())
        # 表示の設定
        self.dar = 0.0               # 映像の表示上の縦横比（ファイル情報から）
        self.stereo = "2d"           # "2d" / "sbs" / "tab"
        self.stereo_view = STEREO_PASS
        self.zoom = False            # 黒帯を消す拡大表示
        self.content: tuple | None = None  # 黒帯を除いた絵の範囲 (w, h, x, y)（元の画素単位）
        self.native = QSizeF()
        # 字幕
        self.sub = QLabel(self.viewport())
        self.sub.setAlignment(Qt.AlignHCenter | Qt.AlignBottom)
        self.sub.setWordWrap(True)
        self.sub.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.sub.setStyleSheet("color: white; background: rgba(0,0,0,150); padding: 4px 12px; border-radius: 6px;")
        self.sub.hide()
        # 画像字幕（Blu-ray の PGS・DVD の VobSub）は画像のまま重ねる
        self.sub_img = QLabel(self.viewport())
        self.sub_img.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.sub_img.setStyleSheet("background: transparent;")
        self.sub_img.hide()
        self._img_cue = None
        self._img_pix: QPixmap | None = None
        self._map = None             # 映像の元の画素 → 画面の位置 (ox, oy, sx, sy)
        self.visible_rect = QRectF()
        # 再生中はマウスカーソルを隠す（動かした時だけ一時的に出す）
        self.cursor_hide_ms = 2500
        self._auto_hide = False
        self._cursor_timer = QTimer(self)
        self._cursor_timer.setSingleShot(True)
        self._cursor_timer.timeout.connect(self._hide_cursor)
        self.setMouseTracking(True)
        self.viewport().setMouseTracking(True)

    def set_cursor_auto_hide(self, on: bool):
        self._auto_hide = on
        if on:
            self._cursor_timer.start(self.cursor_hide_ms)
        else:
            self._cursor_timer.stop()
            self.viewport().unsetCursor()

    def cursor_hidden(self) -> bool:
        return self.viewport().cursor().shape() == Qt.BlankCursor

    def _hide_cursor(self):
        if self._auto_hide:
            self.viewport().setCursor(Qt.BlankCursor)

    def mouseMoveEvent(self, e):
        if self._auto_hide:
            self.viewport().unsetCursor()
            self._cursor_timer.start(self.cursor_hide_ms)
        super().mouseMoveEvent(e)

    def mouseDoubleClickEvent(self, e):
        if self._on_double:
            self._on_double()

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self.relayout()

    def set_display(self, dar=None, stereo=None, stereo_view=None, zoom=None, content="keep"):
        if dar is not None:
            self.dar = dar
        if stereo is not None:
            self.stereo = stereo
        if stereo_view is not None:
            self.stereo_view = stereo_view
        if zoom is not None:
            self.zoom = zoom
        if content != "keep":
            self.content = content
        self.relayout()

    def relayout(self):
        vw, vh = max(1, self.viewport().width()), max(1, self.viewport().height())
        self.scene_.setSceneRect(0, 0, vw, vh)
        nat = self.item.nativeSize()
        if nat.isEmpty():
            return
        self.native = nat
        nw, nh = nat.width(), nat.height()
        dar = self.dar if self.dar > 0 else nw / nh
        iw, ih = nh * dar, nh  # 画素の縦横比を補正した大きさ
        self.item.setSize(QSizeF(iw, ih))
        rx, ry, rw, rh = 0.0, 0.0, iw, ih
        aspect = iw / ih
        if self.stereo != "2d" and self.stereo_view == STEREO_LEFT:
            if self.stereo == "sbs":
                rw = iw / 2
                aspect = dar if dar < 3.0 else dar / 2  # ハーフ SBS は横に2倍に伸ばす
            else:
                rh = ih / 2
                aspect = dar if dar > 1.0 else dar * 2
        if self.content and self.stereo == "2d":
            cw, ch, cx, cy = self.content
            sx, sy = iw / nw, ih / nh
            rx, ry, rw, rh = cx * sx, cy * sy, cw * sx, ch * sy
            aspect = rw / rh
        if self.zoom:  # 黒帯を消す: 画面いっぱいに（はみ出した分は切れる）
            H = max(vh, vw / aspect)
        else:
            H = min(vh, vw / aspect)
        W = H * aspect
        sx, sy = W / rw, H / rh
        self.item.setTransform(QTransform.fromScale(sx, sy))
        left, top = (vw - W) / 2, (vh - H) / 2
        self.item.setPos(left - rx * sx, top - ry * sy)
        vis = QRectF(left, top, W, H).intersected(QRectF(0, 0, vw, vh))
        self.clip.setRect(vis)
        self.visible_rect = vis
        self._map = (left - rx * sx, top - ry * sy, sx * iw / nw, sy * ih / nh)
        self._place_sub()
        self._place_sub_image()

    def set_subtitle_image(self, cue):
        """画像字幕を出す（cue: bitmap_subs.BitmapCue。None で消す）。"""
        if cue is None:
            if self.sub_img.isVisible():
                self.sub_img.hide()
            self._img_cue = None
            return
        if cue is not self._img_cue:
            self._img_cue = cue
            data = cue.rgba()
            img = QImage(data, cue.w, cue.h, cue.w * 4, QImage.Format_RGBA8888).copy()
            self._img_pix = QPixmap.fromImage(img)
            self._place_sub_image()
        if not self.sub_img.isVisible():
            self.sub.hide()
            self.sub_img.show()

    def _place_sub_image(self):
        """画像字幕の置き場所。2D は字幕の画面上の位置のまま（映像に合わせて拡大・縮小）、
        3D は文字の字幕と同じく、見えている映像の下の真ん中（安全な位置）。どちらも画面の内側に収める。"""
        cue, pix = self._img_cue, self._img_pix
        if cue is None or pix is None:
            return
        vw, vh = max(1, self.viewport().width()), max(1, self.viewport().height())
        vis = self.visible_rect if not self.visible_rect.isEmpty() else QRectF(0, 0, vw, vh)
        nw = self.native.width() or cue.canvas_w
        nh = self.native.height() or cue.canvas_h
        if self.stereo == "2d":
            if self._map:
                ox, oy, sx, sy = self._map
                kx, ky = nw / max(1, cue.canvas_w), nh / max(1, cue.canvas_h)  # 字幕の画面 → 映像の元の画素
            else:  # 映像の大きさがまだ分からない時は、字幕の画面を画面いっぱいに収めて置く
                a = (self.dar or cue.canvas_w / max(1, cue.canvas_h))
                H = min(vh, vw / a)
                Wd = H * a
                ox, oy = (vw - Wd) / 2, (vh - H) / 2
                kx = ky = 1.0
                sx, sy = Wd / max(1, cue.canvas_w), H / max(1, cue.canvas_h)
            w, h = cue.w * kx * sx, cue.h * ky * sy
            x, y = ox + cue.x * kx * sx, oy + cue.y * ky * sy
        else:
            k = vis.height() / max(1, cue.canvas_h)
            w, h = cue.w * k, cue.h * k
            x = (vw - w) / 2
            y = min(vis.bottom(), vh) - vh * 0.06 - h
        if w > vw * 0.96:  # 画面からはみ出す時は縮める
            f = vw * 0.96 / w
            w, h = w * f, h * f
        x = max(0.0, min(x, vw - w))
        y = max(0.0, min(y, vh - h))
        W, H = max(1, int(round(w))), max(1, int(round(h)))
        self.sub_img.setPixmap(pix.scaled(W, H, Qt.IgnoreAspectRatio, Qt.SmoothTransformation))
        self.sub_img.setGeometry(int(round(x)), int(round(y)), W, H)

    def set_subtitle(self, text: str):
        if not text:
            self.sub.hide()
            return
        if self.sub.text() != text or not self.sub.isVisible():
            self.sub.setText(text)
            self._place_sub()
            self.sub.show()

    def _place_sub(self):
        """字幕は常に画面の内側（安全な位置）に置く。拡大表示で絵がはみ出していても切れない。"""
        vw, vh = self.viewport().width(), self.viewport().height()
        f = self.sub.font()
        f.setPixelSize(max(14, int(vh * 0.045)))
        self.sub.setFont(f)
        maxw = int(vw * 0.86)
        fm = self.sub.fontMetrics()
        text_w = max((fm.horizontalAdvance(line) for line in self.sub.text().split("\n")), default=0) + 30
        w = min(maxw, text_w)
        self.sub.setFixedWidth(w)
        h = self.sub.heightForWidth(w)
        self.sub.setFixedHeight(max(h, fm.height() + 10))
        h = self.sub.height()
        vis = self.visible_rect if not self.visible_rect.isEmpty() else QRectF(0, 0, vw, vh)
        bottom = min(vis.bottom(), vh) - vh * 0.06
        self.sub.move(int((vw - w) / 2), int(max(0, bottom - h)))
