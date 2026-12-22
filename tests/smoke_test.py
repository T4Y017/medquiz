"""Uçtan uca hızlı kontrol (yapay zekâ taklit edilir, ağ gerekmez). Değişiklikten sonra çalıştır:

    QT_QPA_PLATFORM=offscreen python tests/smoke_test.py

Her sayfayı açar; quiz (test/boşluk/eşleştirme/şekilli), yanlış tekrarı, özet (tablo onarımı), bilgi kartları,
sohbet, geri bildirim ve iki 'bilgisayar' arası eşitlemeyi dener. Hata varsa çıkış kodu 1.
"""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
TMP = Path(tempfile.mkdtemp(prefix="mq_smoke_"))
os.environ["MEDQUIZ_DATA_DIR"] = str(TMP / "data")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
(TMP / "data").mkdir()
BOOK = TMP / "test_book.pdf"
subprocess.run([sys.executable, str(ROOT / "tools" / "make_test_book.py"), str(BOOK), "40"], check=True,
               stdout=subprocess.DEVNULL)

from PySide6.QtCore import QTimer  # noqa: E402
from PySide6.QtGui import QDesktopServices  # noqa: E402
from PySide6.QtWidgets import QApplication, QDialog, QMessageBox  # noqa: E402

FAILS: list[str] = []
LOG: list[str] = []


def check(name, cond, info=""):
    (LOG if cond else FAILS).append(f"{'OK  ' if cond else 'FAIL'} {name} {info}".rstrip())


class Fake:
    label = "fake"
    fell_back = False
    last_finish = "stop"

    def complete_json(self, system, user, **k):
        text = user if isinstance(user, str) else " ".join(p.get("text", "") for p in user if p["type"] == "text")
        if "ŞEKİLLİ bilgi kartı" in system:
            n = sum(1 for p in user if p["type"] == "image")
            return {"cards": [{"figure": i + 1, "usable": True, "front": "Bu görüntüdeki bulgu nedir?",
                               "back": "ST yükselmesi"} for i in range(n)]}
        if "bilgi kartı" in system:
            return {"cards": [{"front": "Allerjik rinitte ilk basamak?", "back": "İntranazal steroid"},
                              {"front": "DKA'da pH eşiği?", "back": "< 7,30"}]}
        if "ŞEKİL" in text or "şekil" in system.lower():
            n = sum(1 for p in user if p["type"] == "image") if isinstance(user, list) else 0
            return {"questions": [{"figure": i + 1, "usable": True, "topic": "Kardiyoloji",
                                   "question": f"Görüntüdeki bulgu hangisiyle uyumludur? ({i})",
                                   "options": ["STEMI", "Perikardit", "Normal", "Hiperkalemi", "Brugada"],
                                   "answer_index": 0} for i in range(n)]}
        if "tables" in system.lower() and "TABLOLARI" in system:
            return {"tables": []}
        qs = []
        import re
        m = re.search(r"Toplam (\d+) soru yaz: (.*?)\. Başka", text)
        plan = {}
        if m:
            for n, t in re.findall(r"(\d+) adet (çoktan|boşluk|eşleştirme)", m.group(2)):
                plan[t] = int(n)
        elif "TEKRAR" in text.upper():
            plan = {"çoktan": 5, "eşleştirme": 5}
        else:
            plan = {"çoktan": 2}
        for i in range(plan.get("çoktan", 0)):
            qs.append({"type": "mcq", "topic": "DKA", "question": f"DKA sorusu {len(LOG)}-{i}?",
                       "options": ["a", "b", "c", "d", "e"], "answer_index": 0, "explanation": "çünkü"})
        for i in range(plan.get("boşluk", 0)):
            qs.append({"type": "fill", "topic": "DKA", "question": f"DKA'da ilk tedavi ____ verilmesidir ({i}).",
                       "blanks": [{"answer": "sıvı", "alternatives": ["serum"]}]})
        for i in range(plan.get("eşleştirme", 0)):
            qs.append({"type": "match", "topic": "DKA", "question": f"Eşleştir {i}",
                       "pairs": [{"left": "pH", "right": "<7,3"}, {"left": "HCO3", "right": "<18"},
                                 {"left": "Glukoz", "right": ">250"}]})
        return {"questions": qs}

    def complete(self, system, msgs, **k):
        if "OCR" in system:
            pages = [p["text"].split()[1].rstrip(":") for p in msgs[-1]["content"]
                     if p["type"] == "text" and p["text"].startswith("Sayfa ")]
            return "\n".join(f"=== SAYFA {n} ===\nDiyabetik ketoasidoz tedavisi: sıvı ve insülin." for n in pages)
        return "**Özet tablosu: x**\n\n| a | b |\n|---|---|\n| 1 | 2 |"

    def stream(self, system, messages, **k):
        yield "## Tedavi\n**Tablo 1: Başlangıç tedavisi**\n| Basamak | Doz |\n|---|---|\n| Sıvı | 1 L |\n"
        yield "\n" + "Açıklama metni. " * 60


def main() -> int:
    for k in ("information", "warning", "critical"):
        setattr(QMessageBox, k, staticmethod(lambda *a, **kw: QMessageBox.Ok))
    QMessageBox.question = staticmethod(lambda *a, **kw: QMessageBox.Yes)
    QMessageBox.exec = lambda self: 0
    QDialog.exec = lambda self: 1
    QDesktopServices.openUrl = staticmethod(lambda u: True)
    qa = QApplication(sys.argv)
    import app as appmod
    from core.ingest import chunk_doc, load_any
    from ui import style
    from ui.context import AppContext
    ctx = AppContext()
    ctx.embedder = None
    ctx.retriever.embedder = None
    ctx.settings.gemini_api_key = "test"
    ctx.settings.provider = "gemini"
    fac = lambda *a, **k: Fake()  # noqa: E731
    ctx.engine.llm_factory = fac
    ctx.summary_engine.llm_factory = fac
    doc = load_any(str(BOOK))
    ctx.db.add_document(doc.title, doc.source, doc.kind, chunk_doc(doc))
    ctx.notify_library_changed()
    qa.setStyleSheet(style.stylesheet(11))
    w = appmod.MainWindow(ctx)
    w.resize(1180, 820)
    w.show()
    steps = []

    def step(fn, delay=500):
        steps.append((fn, delay))

    def run():
        if not steps:
            qa.quit()
            return
        fn, delay = steps.pop(0)
        try:
            fn()
        except Exception:  # noqa: BLE001
            FAILS.append("EXC " + traceback.format_exc(limit=4))
        QTimer.singleShot(delay, run)

    for name in w.PAGES:
        step(lambda n=name: (w.go(n), check(f"sayfa açılır: {n}", w.stack.currentIndex() == w.PAGES.index(n))), 150)
    qp = w.quiz
    step(lambda: (w.go("Quiz"), qp.set_counts(mcq=2, fill=1, match=1, image=1), qp.start()), 2500)
    step(lambda: check("quiz türleri", {"mcq", "fill", "match"} <= {q["type"] for q in qp.questions}
                       and any(q.get("image") for q in qp.questions), str([q["type"] for q in qp.questions])))

    def answer_all():
        for i, q in enumerate(qp.questions):
            qp.go(i)
            if q["type"] == "mcq":
                qp.answer_mcq((q["answer_index"] + 1) % 5)
            elif q["type"] == "fill":
                for e in qp.fill_edits:
                    e.setText("Serum")
                qp.answer_fill()
            elif q["type"] == "match":
                qp.reveal_match()
        check("cevaplar kaydedildi", len(qp.results) == len(qp.questions))
        check("boşluk hoşgörülü kontrol", any(r.get("oks") == [True] for r in qp.results.values()))
        check("bu quizin yanlışları", len(qp.session_wrong_ids()) >= 1)
    step(answer_all)
    step(lambda: qp.start_review(scope="session"), 2000)
    step(lambda: check("yanlış tekrarı", qp.review_mode and len(qp.questions) > 0))
    sp = w.summary
    step(lambda: (w.go("Özet"), sp.select_docs([d["id"] for d in ctx.db.list_documents()]),
                  sp.set_pages(ctx.db.list_documents()[0]["id"], "6-7"), sp.run()), 2500)
    step(lambda: check("özet kaydedildi ve tablo onarıldı", bool(ctx.db.list_summaries()) and
                       "\n\n| Basamak" in (sp.current or {}).get("markdown", "")))
    step(lambda: sp.make_cards(), 1500)
    step(lambda: check("özetten kart", len(ctx.db.list_cards(ctx.profile)) >= 2))
    step(lambda: (w.go("Kartlar"), w.cards.start_study(due_only=True, deck=None), w.cards.reveal(), w.cards.answer(True)))
    step(lambda: check("kart çalışma", ctx.db.list_cards(ctx.profile)[0]["reviews"] >= 0))
    step(lambda: (w.go("Sohbet"), w.chat.input.setPlainText("DKA tedavisi nedir?"), w.chat.send()), 1200)
    step(lambda: check("sohbet cevabı", any(m["role"] == "assistant" for m in w.chat.history)))
    step(lambda: (w.go("Geri bildirim"), w.feedback.text.setPlainText("Deneme geri bildirimi"),
                  w.feedback.save(send=False)))
    step(lambda: check("geri bildirim kaydı", len(ctx.db.list_feedback()) == 1))
    step(lambda: (w.go("İstatistik"), check("istatistik", w.stats.t_topic.rowCount() >= 1)))

    def gemini_network_error():
        # Ağ bağlantıyı keserse (ConnectionResetError 10054) kullanıcı teknik ayrıntı yerine anlaşılır bir açıklama görür
        import requests
        from core.config import Settings
        from core.llm import LLMError, RoutedLLM
        s = Settings()
        s.gemini_api_key, s.provider = "test", "gemini"

        def reset(*a, **k):
            raise requests.ConnectionError(("Connection aborted.", ConnectionResetError(10054, "zorla kapatıldı")))
        old_post, old_budget = requests.Session.post, RoutedLLM.WAIT_BUDGET
        requests.Session.post, RoutedLLM.WAIT_BUDGET = reset, 0
        try:
            RoutedLLM(s).complete("sistem", [{"role": "user", "content": "deneme"}])
            check("Gemini bağlantı hatası açıklaması", False, "hata bekleniyordu")
        except LLMError as e:
            msg = str(e)
            check("Gemini bağlantı hatası açıklaması", getattr(e, "network", False) and "10054" not in msg
                  and "Connection aborted" not in msg and "telefonun internet paylaşımı" in msg
                  and "ikinci bir yapay zekâ anahtarı" in msg and msg.count("bağlanılamadı") == 1, msg)
        finally:
            requests.Session.post, RoutedLLM.WAIT_BUDGET = old_post, old_budget
            RoutedLLM._cooldown_until.clear()
    step(gemini_network_error)

    def sync_test():
        from core.config import Settings
        from core.db import Database
        from core.sync import Account, SyncEngine
        b, sb = Database(TMP / "b.db"), Settings()
        cloud = TMP / "cloud"
        cloud.mkdir()
        SyncEngine(ctx.db, ctx.settings).sync(Account.create(str(cloud), "pw1234"))
        SyncEngine(b, sb).sync(Account.open(str(cloud), "pw1234"), initial=True)
        check("eşitleme", sb.gemini_api_key == "test" and len(b.list_documents()) == 1
              and len(b.list_cards(ctx.profile)) >= 2)
    step(sync_test)

    def ocr_and_figure_cards():
        import pypdfium2 as pdfium
        from core.cards import figure_cards
        from core.ingest import NeedsOCR, apply_ocr, load_any
        from core.ocr import ocr_doc
        pdf = pdfium.PdfDocument(str(BOOK))
        imgs = [pdf[i].render(scale=1.2).to_pil().convert("RGB") for i in (5, 6)]
        pdf.close()
        scanned = TMP / "scanned.pdf"
        imgs[0].save(scanned, save_all=True, append_images=imgs[1:])
        try:
            load_any(str(scanned))
            check("taranmış PDF algılandı", False)
            return
        except NeedsOCR as e:
            doc = apply_ocr(e.doc, ocr_doc(e.doc, fac))
        check("taranmış PDF metne çevrildi", len(doc.sections) == 2 and "ketoasidoz" in doc.sections[0][1])
        src = ctx.summary_engine.build_source(ctx.db.list_documents()[0]["id"], "8-9")
        cards = figure_cards(ctx.summary_engine, src, fac, n=2)
        check("şekilli kart", len(cards) >= 1 and bool(cards[0].get("image")))
    step(ocr_and_figure_cards)

    def image_cards():
        # dışarıdan resimle kart: dosya adından cevap, kitap şekli listesi, düzenleyicide resim, yapay zekâ toplu
        import base64
        from PIL import Image
        from core import figures
        from core.cards import ai_image_cards, answer_from_caption, answer_from_filename
        from ui.cards_page import CardDialog
        from ui.image_cards import ImageCardsDialog
        check("dosya adından cevap", answer_from_filename("02_Sol_alt_lob_pnomonisi.jpg") == "Sol alt lob pnomonisi"
              and answer_from_filename("IMG_20261222_101112.jpg") == "")
        check("şekil başlığından cevap", answer_from_caption("Şekil 2. Akut inferior MI") == "Akut inferior MI")
        p1 = TMP / "Akut_inferior_MI.png"
        Image.new("RGB", (1600, 900), (200, 30, 30)).save(p1)
        p2 = TMP / "IMG_0001.jpg"
        Image.new("RGB", (400, 300), (30, 30, 200)).save(p2)
        dlg = ImageCardsDialog(ctx)
        dlg.add_paths([str(p1), str(p2)])
        cards = dlg.build_cards()
        check("resimlerden kart", len(cards) == 2 and cards[0]["back"] == "Akut inferior MI" and cards[1]["back"] == ""
              and all(c["image"] for c in cards))
        from PIL import Image as I2
        import io
        im = I2.open(io.BytesIO(base64.b64decode(cards[0]["image"])))
        check("resim küçültüldü", max(im.size) <= 1100, str(im.size))
        res = ai_image_cards(fac(), [{"image": c["image"], "hint": ""} for c in cards])
        check("yapay zekâ toplu resim kartı", len(res) == 2 and res[0]["back"])
        added = ctx.db.add_cards(cards, "Resim testi", "resim", ctx.profile)
        check("aynı soru farklı resim kaydedildi", added == 2, str(added))
        figs = figures.list_figures(str(BOOK), list(range(1, 12)), 1)
        check("kitap şekilleri listelendi", len(figs) >= 1, str(len(figs)))
        cd = CardDialog({"deck": "x", "front": "s", "back": "c", "image": cards[0]["image"]}, ["x"])
        check("kart düzenleyicide resim", cd.values()["image"] == cards[0]["image"])
        cd.image.set("")
        check("resim kaldırıldı", cd.values()["image"] == "")
        cid = ctx.db.list_cards(deck="Resim testi", profile=ctx.profile)[0]["id"] if hasattr(ctx.db, "list_cards") else None
        if cid:
            ctx.db.update_card(cid, image="")
            check("karttan resim silindi", not [c for c in ctx.db.list_cards(deck="Resim testi", profile=ctx.profile)
                                                if c["id"] == cid][0]["image"])
    step(image_cards)
    QTimer.singleShot(300, run)
    qa.exec()
    print("\n".join(LOG))
    if FAILS:
        print("\n".join(FAILS))
        print(f"\nSONUÇ: {len(FAILS)} HATA")
        return 1
    print(f"\nSONUÇ: hepsi tamam ({len(LOG)} kontrol)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
