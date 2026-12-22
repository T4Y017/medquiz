"""Dışarıdan resimle bilgi kartı: bilgisayardaki resimler, panodaki ekran görüntüsü ya da kitaptaki şekiller.

Cevap (arka yüz) yapay zekâsız doldurulabilir: dosya adından ya da kitaptaki şekil başlığından. İstenirse yapay zekâ
yalnızca soru–cevabı yazar; görüntüler küçültülüp toplu gönderildiği için az kota harcar."""
from __future__ import annotations

import base64
from pathlib import Path

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QGuiApplication, QIcon, QImage, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView, QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout, QHBoxLayout, QLabel,
    QLineEdit, QListWidget, QListWidgetItem, QMessageBox, QProgressBar, QPushButton, QVBoxLayout, QWidget,
)

from core.cards import DEFAULT_IMAGE_QUESTION, IMG_EXT, answer_from_caption, answer_from_filename, image_to_b64

from .context import AppContext

ANSWER_MODES = [("hint", "Dosya adından / kitaptaki şekil başlığından (yapay zekâ yok, kota harcamaz)"),
                ("ai", "Yapay zekâ yazsın (soru ve cevap; az kota harcar)"),
                ("blank", "Boş bırak — kaydetmeden önce kendim yazacağım")]


def qimage_to_b64(img: QImage) -> str:
    from PySide6.QtCore import QBuffer, QByteArray, QIODevice
    ba = QByteArray()
    buf = QBuffer(ba)
    buf.open(QIODevice.WriteOnly)
    img.save(buf, "PNG")
    return image_to_b64(bytes(ba))


def b64_icon(b64: str, size: int = 72) -> QIcon:
    pm = QPixmap()
    pm.loadFromData(base64.b64decode(b64))
    return QIcon(pm.scaled(size, size, Qt.KeepAspectRatio, Qt.SmoothTransformation))


def clipboard_image_b64() -> str | None:
    cb = QGuiApplication.clipboard()
    img = cb.image()
    if img is not None and not img.isNull():
        return qimage_to_b64(img)
    md = cb.mimeData()
    if md and md.hasUrls():
        for u in md.urls():
            p = Path(u.toLocalFile())
            if p.suffix.lower() in IMG_EXT and p.is_file():
                return image_to_b64(p.read_bytes())
    return None


class ImageField(QWidget):
    """Kart düzenleyicide tek resim: önizleme + dosyadan seç / panodan yapıştır / kaldır."""

    def __init__(self, b64: str = "", parent=None):
        super().__init__(parent)
        self.b64 = b64 or ""
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.preview = QLabel()
        self.preview.setFixedSize(150, 110)
        self.preview.setAlignment(Qt.AlignCenter)
        self.preview.setStyleSheet("border:1px dashed #94a3b8; border-radius:8px; color:#64748b;")
        lay.addWidget(self.preview)
        col = QVBoxLayout()
        pick = QPushButton("Resim seç…")
        pick.clicked.connect(self.pick)
        paste = QPushButton("Panodan yapıştır (Ctrl+V)")
        paste.setToolTip("Ekran görüntüsü aldıktan (Win+Shift+S) sonra buraya yapıştırabilirsin")
        paste.clicked.connect(self.paste)
        self.rm = QPushButton("Kaldır")
        self.rm.clicked.connect(lambda: self.set(""))
        for b in (pick, paste, self.rm):
            col.addWidget(b)
        col.addStretch()
        lay.addLayout(col)
        lay.addStretch()
        self.set(self.b64)

    def set(self, b64: str):
        self.b64 = b64 or ""
        if self.b64:
            pm = QPixmap()
            pm.loadFromData(base64.b64decode(self.b64))
            self.preview.setPixmap(pm.scaled(146, 106, Qt.KeepAspectRatio, Qt.SmoothTransformation))
        else:
            self.preview.clear()
            self.preview.setText("resim yok")
        self.rm.setEnabled(bool(self.b64))

    def pick(self):
        path, _ = QFileDialog.getOpenFileName(self, "Resim seç", str(Path.home()),
                                              "Resimler (" + " ".join("*" + e for e in IMG_EXT) + ")")
        if path:
            try:
                self.set(image_to_b64(Path(path).read_bytes()))
            except Exception as e:  # noqa: BLE001
                QMessageBox.warning(self, "Resim", f"Resim açılamadı: {e}")

    def paste(self):
        b64 = clipboard_image_b64()
        if b64:
            self.set(b64)
        else:
            QMessageBox.information(self, "Pano", "Panoda resim yok. Önce bir ekran görüntüsü al ya da resmi kopyala.")


class FigurePicker(QDialog):
    """Kütüphanedeki bir PDF'in sayfalarındaki şekilleri küçük önizlemelerle listeler; seçilenler eklenir."""

    def __init__(self, ctx: AppContext, parent=None):
        super().__init__(parent)
        self.ctx = ctx
        self.setWindowTitle("Kitaptaki şekillerden seç")
        self.resize(760, 600)
        self.figs: list = []
        lay = QVBoxLayout(self)
        row = QHBoxLayout()
        self.doc_cb = QComboBox()
        for d in ctx.db.list_documents():
            if d["kind"] == "pdf" and Path(d["source"]).exists():
                self.doc_cb.addItem(d["title"][:70], d["id"])
        self.pages = QLineEdit()
        self.pages.setPlaceholderText("sayfalar, örn. 120-160")
        self.pages.setFixedWidth(170)
        self.find_btn = QPushButton("Şekilleri bul")
        self.find_btn.setObjectName("primary")
        self.find_btn.clicked.connect(self.find)
        row.addWidget(QLabel("Kitap:"))
        row.addWidget(self.doc_cb, 1)
        row.addWidget(self.pages)
        row.addWidget(self.find_btn)
        lay.addLayout(row)
        self.prog = QProgressBar()
        self.prog.hide()
        lay.addWidget(self.prog)
        self.info = QLabel("Yalnızca kitabın içine resim olarak gömülü görüntüler bulunur (röntgen, EKG, histoloji, "
                           "fotoğraf…). Yapay zekâ kullanılmaz.")
        self.info.setObjectName("muted")
        self.info.setWordWrap(True)
        lay.addWidget(self.info)
        self.list = QListWidget()
        self.list.setIconSize(QSize(110, 110))
        self.list.setSelectionMode(QAbstractItemView.NoSelection)
        self.list.itemClicked.connect(lambda it: it.setCheckState(
            Qt.Unchecked if it.checkState() == Qt.Checked else Qt.Checked))
        lay.addWidget(self.list, 1)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.button(QDialogButtonBox.Ok).setText("Seçilenleri ekle")
        bb.button(QDialogButtonBox.Cancel).setText("Vazgeç")
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)
        if not self.doc_cb.count():
            self.info.setText("Kütüphanede PDF yok. Önce Kütüphane sekmesinden bir kitap ekle.")
            self.find_btn.setEnabled(False)

    def find(self):
        from core import figures
        from core.summary import parse_pages, pdf_page_count
        did = self.doc_cb.currentData()
        d = self.ctx.db.get_document(did)
        n = pdf_page_count(d["source"])
        spec = self.pages.text().strip()
        pages = parse_pages(spec, n) if spec else list(range(1, min(n, 200) + 1))
        if not pages:
            QMessageBox.information(self, "Sayfalar", "Sayfa aralığı anlaşılmadı (örn. 120-160).")
            return
        self.find_btn.setEnabled(False)
        self.prog.setRange(0, len(pages))
        self.prog.setValue(0)
        self.prog.show()
        self.list.clear()

        def done(figs):
            self.prog.hide()
            self.find_btn.setEnabled(True)
            self.figs = figs
            for f in figs:
                b64 = base64.b64encode(f.image).decode()
                cap = f.caption or ""
                it = QListWidgetItem(b64_icon(b64, 110), f"s. {f.page}" + (f" — {cap}" if cap else ""))
                it.setData(Qt.UserRole, {"image": b64, "hint": answer_from_caption(cap), "caption": cap,
                                         "source": f"{d['title'][:50]} — s. {f.page}"})
                it.setFlags(Qt.ItemIsEnabled)
                it.setCheckState(Qt.Checked)
                self.list.addItem(it)
            self.info.setText(f"{len(figs)} şekil bulundu{' (en fazla 80 gösterilir)' if len(figs) >= 80 else ''}. "
                              "İstemediklerinin işaretini kaldır." if figs else
                              "Bu sayfalarda şekil bulunamadı. (Taranmış sayfalar ve çizgiyle çizilmiş şemalar "
                              "bulunamaz; o durumda ekran görüntüsü alıp “Panodan yapıştır”ı kullanabilirsin.)")

        def fail(e):
            self.prog.hide()
            self.find_btn.setEnabled(True)
            QMessageBox.warning(self, "Şekiller", str(e))

        self.ctx.runner.start(lambda p, t: figures.list_figures(d["source"], pages, did,
                                                                progress=lambda i, n: p((i, n))),
                              on_progress=lambda ev: self.prog.setValue(ev[0]), on_result=done, on_error=fail)

    def chosen(self) -> list[dict]:
        return [self.list.item(i).data(Qt.UserRole) for i in range(self.list.count())
                if self.list.item(i).checkState() == Qt.Checked]


class ImageCardsDialog(QDialog):
    """Resimlerden toplu kart: resimleri topla, soru ve cevap yöntemini seç."""

    def __init__(self, ctx: AppContext, parent=None):
        super().__init__(parent)
        self.ctx = ctx
        self.setWindowTitle("Resimlerden bilgi kartı")
        self.resize(820, 640)
        self.setAcceptDrops(True)
        lay = QVBoxLayout(self)
        info = QLabel("Kartın ön yüzüne gelecek resimleri ekle: bilgisayarındaki resimler, ekran görüntüsü ya da "
                      "kitaptaki şekiller. Resimleri bu pencereye sürükleyip bırakabilirsin de. <b>İpucu:</b> resim "
                      "dosyasına cevabı ad olarak verirsen (ör. “Sol alt lob pnömonisi.jpg”) kart kendiliğinden "
                      "dolar; bir resmin cevabını yazmak için üstüne çift tıkla.")
        info.setWordWrap(True)
        lay.addWidget(info)
        row = QHBoxLayout()
        b1 = QPushButton("🖼 Bilgisayardan resim ekle…")
        b1.clicked.connect(self.add_files)
        b2 = QPushButton("📋 Panodan yapıştır")
        b2.setToolTip("Win+Shift+S ile ekran görüntüsü al, sonra buraya bas (ya da Ctrl+V)")
        b2.clicked.connect(self.paste)
        b3 = QPushButton("📚 Kitaptaki şekillerden…")
        b3.clicked.connect(self.add_figures)
        clr = QPushButton("Temizle")
        clr.clicked.connect(lambda: (self.list.clear(), self._count()))
        for b in (b1, b2, b3):
            row.addWidget(b)
        row.addStretch()
        row.addWidget(clr)
        lay.addLayout(row)
        self.list = QListWidget()
        self.list.setIconSize(QSize(84, 84))
        self.list.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.list.setToolTip("Cevabı yazmak/düzeltmek için çift tıkla · çıkarmak için seçip Delete")
        self.list.itemDoubleClicked.connect(self.edit_hint)
        lay.addWidget(self.list, 1)
        self.count_lbl = QLabel("")
        self.count_lbl.setObjectName("muted")
        lay.addWidget(self.count_lbl)
        f = QFormLayout()
        self.question = QLineEdit(ctx.settings.extra.get("image_card_q", DEFAULT_IMAGE_QUESTION))
        self.question.setToolTip("Her kartın ön yüzünde resmin altında yazacak soru (yapay zekâ seçeneğinde o yazar)")
        f.addRow("Ön yüz sorusu", self.question)
        self.mode = QComboBox()
        for k, v in ANSWER_MODES:
            self.mode.addItem(v, k)
        self.mode.setCurrentIndex(max(0, self.mode.findData(ctx.settings.extra.get("image_card_mode", "hint"))))
        f.addRow("Arka yüz (cevap)", self.mode)
        decks = [d["deck"] for d in ctx.db.card_decks(ctx.profile)]
        self.deck = QComboBox()
        self.deck.setEditable(True)
        self.deck.addItems(decks or ["Resimli kartlar"])
        self.deck.setCurrentText(decks[0] if decks else "Resimli kartlar")
        f.addRow("Deste", self.deck)
        lay.addLayout(f)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        self.ok = bb.button(QDialogButtonBox.Ok)
        self.ok.setText("Kartları hazırla")
        self.ok.setObjectName("primary")
        bb.button(QDialogButtonBox.Cancel).setText("Vazgeç")
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)
        self._count()

    # --- ekleme
    def _add(self, b64: str, hint: str, label: str, source: str = ""):
        it = QListWidgetItem(b64_icon(b64, 84), label + (f"\ncevap: {hint}" if hint else "\ncevap: (boş)"))
        it.setData(Qt.UserRole, {"image": b64, "hint": hint, "source": source})
        self.list.addItem(it)
        self._count()

    def add_paths(self, paths: list[str]):
        bad = []
        for p in paths:
            path = Path(p)
            if path.suffix.lower() not in IMG_EXT:
                continue
            try:
                self._add(image_to_b64(path.read_bytes()), answer_from_filename(path.name), path.name)
            except Exception:  # noqa: BLE001
                bad.append(path.name)
        if bad:
            QMessageBox.warning(self, "Resim", "Açılamayan resimler: " + ", ".join(bad[:10]))

    def add_files(self):
        paths, _ = QFileDialog.getOpenFileNames(self, "Resimleri seç", str(Path.home()),
                                                "Resimler (" + " ".join("*" + e for e in IMG_EXT) + ")")
        self.add_paths(paths)

    def paste(self):
        b64 = clipboard_image_b64()
        if not b64:
            QMessageBox.information(self, "Pano", "Panoda resim yok. Önce bir ekran görüntüsü al ya da resmi kopyala.")
            return
        self._add(b64, "", f"Yapıştırılan görüntü {self.list.count() + 1}")

    def add_figures(self):
        dlg = FigurePicker(self.ctx, self)
        if dlg.exec():
            for f in dlg.chosen():
                self._add(f["image"], f["hint"], f["source"] + (f" — {f['caption']}" if f.get("caption") else ""),
                          f["source"])

    def keyPressEvent(self, e):
        if e.key() == Qt.Key_Delete:
            for it in self.list.selectedItems():
                self.list.takeItem(self.list.row(it))
            self._count()
            return
        if e.matches(__import__("PySide6.QtGui", fromlist=["QKeySequence"]).QKeySequence.Paste):
            self.paste()
            return
        super().keyPressEvent(e)

    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls() or e.mimeData().hasImage():
            e.acceptProposedAction()

    def dropEvent(self, e):
        md = e.mimeData()
        if md.hasUrls():
            self.add_paths([u.toLocalFile() for u in md.urls() if u.isLocalFile()])
        elif md.hasImage():
            self._add(qimage_to_b64(QImage(md.imageData())), "", f"Bırakılan görüntü {self.list.count() + 1}")

    def edit_hint(self, it: QListWidgetItem):
        from PySide6.QtWidgets import QInputDialog
        d = dict(it.data(Qt.UserRole))
        text, ok = QInputDialog.getText(self, "Cevap", "Bu resmin cevabı (kartın arka yüzü):", text=d.get("hint", ""))
        if ok:
            d["hint"] = text.strip()
            it.setData(Qt.UserRole, d)
            it.setText(it.text().split("\ncevap:")[0] + (f"\ncevap: {d['hint']}" if d["hint"] else "\ncevap: (boş)"))
            self._count()

    def _count(self):
        n = self.list.count()
        named = sum(1 for i in range(n) if self.list.item(i).data(Qt.UserRole).get("hint"))
        self.count_lbl.setText(f"{n} resim · {named} tanesinin cevabı dosya adından/şekil başlığından hazır"
                               if n else "Henüz resim yok.")
        self.ok.setEnabled(n > 0)

    def items(self) -> list[dict]:
        return [self.list.item(i).data(Qt.UserRole) for i in range(self.list.count())]

    def build_cards(self, ai_result: dict[int, dict] | None = None, blank: bool = False) -> list[dict]:
        q = self.question.text().strip() or DEFAULT_IMAGE_QUESTION
        out = []
        for i, it in enumerate(self.items()):
            front, back = q, ("" if blank else it.get("hint", ""))
            if ai_result and i in ai_result:
                front, back = ai_result[i]["front"], ai_result[i]["back"]
            if it.get("source"):
                back = (back + "\n\n" if back else "") + f"🖼 {it['source']}"
            out.append({"front": front, "back": back, "image": it["image"], "topic": ""})
        return out
