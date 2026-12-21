# embedder.py - Embed MNova  documents inside JPEG pictures
# Copyright (C) 2026  Emmanuel Olufayo <olufayo.emmanuel@ufpe.br>
# Copyright (C) 2026  Armando Navarro-Vázquez <armando.navarro@ufpe.br>
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU Affero General Public License as published
# by the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU Affero General Public License for more details.
#
# You should have received a copy of the GNU Affero General Public License
# along with this program.  If not, see <https://www.gnu.org/licenses/>.

"""
NMR embed window.  One picture = ONE spectrum.

How to use (in MNova):
 1. Open your document and click the page with the spectrum you want.
 2. Run this script (Tools > Run Script). A small window appears (always on top).
 3. Press "Save JPEG" to save the picture into the folder shown in the window.
    Or press "Copy JPEG to clipboard" to only copy it (nothing is saved in your folders);
    then paste it with Ctrl+V where you need it.

Only the selected page is hidden inside the picture (as a one-page .mnova),
with all its processing, peaks and integrals.
The script opens a small temporary copy of your document ("full" tab) and closes it again
by itself, without saving. It then returns to your own tab.
"""
import os, re, sys, time, zlib, base64, hashlib, struct, tempfile, traceback
import MnovaFramework
import MnovaDocument      # needed: teaches Python what a document is
import MnovaNMR
from PySide6.QtWidgets import (QApplication, QWidget, QVBoxLayout, QLabel, QPushButton,
                               QTabBar, QFileDialog, QMessageBox, QAbstractButton)
from PySide6.QtCore import Qt, QUrl, QMimeData, QTimer

OUT_FOLDER = os.path.join(os.path.expanduser("~"), "Downloads")


def val(x):
    return x() if callable(x) else x


# ---------------------------------------------------------------- XMP writer
def embed_in_jpeg(src, payload):
    packed = base64.b64encode(zlib.compress(payload, 9))
    HEAD = (b'<?xpacket begin="\xef\xbb\xbf" id="W5M0MpCehiHzreSzNTczkc9d"?>'
            b'<x:xmpmeta xmlns:x="adobe:ns:meta/"><rdf:RDF '
            b'xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">')
    TAIL = b'</rdf:RDF></x:xmpmeta><?xpacket end="w"?>'
    ext = (HEAD + b'<rdf:Description xmlns:nmr="http://example.org/nmr/1.0/"><nmr:mnova>'
           + packed + b'</nmr:mnova></rdf:Description>' + TAIL)
    guid = hashlib.md5(ext).hexdigest().upper().encode()
    main = (HEAD + b'<rdf:Description xmlns:xmpNote="http://ns.adobe.com/xmp/note/" '
            b'xmpNote:HasExtendedXMP="' + guid + b'"/>' + TAIL)

    def app1(body):
        return b"\xff\xe1" + struct.pack(">H", len(body) + 2) + body

    segs = app1(b"http://ns.adobe.com/xap/1.0/\x00" + main)
    CH = 65000
    for off in range(0, len(ext), CH):
        segs += app1(b"http://ns.adobe.com/xmp/extension/\x00" + guid +
                     struct.pack(">II", len(ext), off) + ext[off:off + CH])
    return src[:2] + segs + src[2:], len(packed)


def read_back(data):
    pos, parts = 2, {}
    tag = b"http://ns.adobe.com/xmp/extension/\x00"
    while data[pos] == 0xFF and data[pos + 1] != 0xDA:
        length = struct.unpack(">H", data[pos + 2:pos + 4])[0]
        body = data[pos + 4:pos + 2 + length]
        if data[pos + 1] == 0xE1 and body.startswith(tag):
            b = body[len(tag):]
            parts[struct.unpack(">II", b[32:40])[1]] = b[40:]
        pos += 2 + length
    got = b"".join(parts[k] for k in sorted(parts))
    return zlib.decompress(base64.b64decode(
        re.search(rb"<nmr:mnova>(.*?)</nmr:mnova>", got).group(1)))


# ---------------------------------------------------------------- helpers
def doc_id(d):
    try:
        return str(val(d.uuid))
    except Exception:
        return str(id(d))


def page_label(page):
    try:
        for it in val(page.items):
            try:
                t = it.title(True)
            except Exception:
                t = val(it.name)
            if t:
                return str(t)
    except Exception:
        pass
    return "spectrum"


def safe_name(s):
    s = re.sub(r"[^A-Za-z0-9 ._-]", "", s).strip().replace(" ", "_")
    return s or "spectrum"


def selected_tab_text():
    for w in QApplication.instance().allWidgets():
        if isinstance(w, QTabBar) and w.count() > 1 and w.isVisible():
            return w.tabText(w.currentIndex())
    return "(unknown)"


def get_active(fw, not_id=None, tries=30):
    """Ask MNova for the active document; wait and retry if it is not ready."""
    last = "no document"
    for _ in range(tries):
        QApplication.processEvents()
        try:
            d = fw.activeDocument
            if d is not None and (not_id is None or doc_id(d) != not_id):
                return d
        except Exception as e:
            last = str(e)[:80]
        time.sleep(0.1)
    raise RuntimeError("MNova did not give the active document (%s)" % last)


# ---------------------------------------------------------------- closing the temporary tab
_NO_WORDS = ("no", "don't save", "dont save", "discard", "close without saving",
             "n\u00e3o", "nao", "n\u00e3o salvar", "nao salvar", "descartar")


def _plain(t):
    return t.replace("&", "").strip().lower()


def _answer_dialogs(state):
    """Called by a timer while we close the temporary tab.
    Answers a 'save changes?' question with NO. It never answers Yes or Save."""
    w = QApplication.instance().activeModalWidget()
    if w is None:
        return
    if isinstance(w, QMessageBox):
        for b in w.buttons():
            role = w.buttonRole(b)
            if role in (QMessageBox.ButtonRole.NoRole, QMessageBox.ButtonRole.DestructiveRole) \
                    or _plain(b.text()) in _NO_WORDS:
                state["answered"] = True
                b.click()
                return
        return
    if isinstance(w, QFileDialog):          # a 'Save As' window: cancel it
        state["answered"] = True
        w.reject()
        return
    for b in w.findChildren(QAbstractButton):
        if b.isVisible() and b.isEnabled() and _plain(b.text()) in _NO_WORDS:
            state["answered"] = True
            b.click()
            return


def _doc_tabbar():
    for w in QApplication.instance().allWidgets():
        if isinstance(w, QTabBar) and w.count() > 1 and w.isVisible():
            return w
    return None


def close_temp_tab(fw, temp_id, back_to_text):
    """Close the temporary 'full' tab (without saving) and go back to the user's tab.
    Safe: it only closes the tab if it is the active one AND the active document is the
    temporary one. Returns True if the tab is gone."""
    try:
        bar = _doc_tabbar()
        if bar is None:
            return False
        idx = bar.currentIndex()
        if _plain(bar.tabText(idx)).rstrip("*").strip() != "full":
            return False
        if doc_id(fw.activeDocument) != temp_id:
            return False
        before = bar.count()
        state = {"answered": False}
        timer = QTimer()
        timer.setInterval(150)
        timer.timeout.connect(lambda: _answer_dialogs(state))
        timer.start()
        try:
            bar.tabCloseRequested.emit(idx)
            for _ in range(30):
                QApplication.processEvents()
                time.sleep(0.05)
        finally:
            timer.stop()
        bar = _doc_tabbar()
        gone = bar is not None and bar.count() < before
        if gone and back_to_text:
            want = back_to_text.rstrip("*").strip()
            for i in range(bar.count()):
                if bar.tabText(i).rstrip("*").strip() == want:
                    bar.setCurrentIndex(i)
                    break
            for _ in range(10):
                QApplication.processEvents()
                time.sleep(0.05)
        return gone
    except Exception:
        traceback.print_exc()
        return False


# ---------------------------------------------------------------- window
class EmbedWindow(QWidget):
    def __init__(self):
        super().__init__()
        self.temp_docs = set()          # documents made by this window
        self.target_dir = getattr(sys, '_nmr_target_dir', OUT_FOLDER)
        self.setWindowTitle("NMR embed: one picture = one spectrum")
        #use qt tool flag to do not block dialogs
        self.setWindowFlag(Qt.WindowType.Tool, True)
        self.resize(460, 320)
        lay = QVBoxLayout(self)
        self.info = QLabel("Click your spectrum page in MNova, then press a button.")
        self.info.setWordWrap(True)
        lay.addWidget(self.info)
        self.folder_label = QLabel("Save into: " + self.target_dir)
        self.folder_label.setWordWrap(True)
        lay.addWidget(self.folder_label)
        bf = QPushButton("Choose folder (for example your VS Code project folder)...")
        bf.clicked.connect(self.choose_folder)
        lay.addWidget(bf)
        b1 = QPushButton("Save JPEG into this folder")
        b2 = QPushButton("Copy JPEG to clipboard (no file is saved in your folders)")
        b1.clicked.connect(lambda: self.run(False))
        b2.clicked.connect(lambda: self.run(True))
        lay.addWidget(b1)
        lay.addWidget(b2)
        self.status = QLabel("")
        self.status.setWordWrap(True)
        lay.addWidget(self.status)

    def choose_folder(self):
        d = QFileDialog.getExistingDirectory(self, "Folder for the pictures", self.target_dir)
        if d:
            self.target_dir = d
            sys._nmr_target_dir = d
            self.folder_label.setText("Save into: " + d)

    def say(self, text):
        self.status.setText(text)
        print(text)
        QApplication.processEvents()

    def run(self, to_clipboard):
        try:
            path = self.make_picture(to_clipboard)
            if to_clipboard:
                md = QMimeData()
                md.setUrls([QUrl.fromLocalFile(path)])
                QApplication.clipboard().setMimeData(md)
                self.say(self.status.text() + "\nCopied to the clipboard. Paste it with Ctrl+V.")
        except Exception as e:
            traceback.print_exc()
            self.say("ERROR (stage: %s): %s" % (getattr(self, "stage", "?"), e))

    def make_picture(self, to_clipboard=False):
        fw = MnovaFramework.Framework.instance
        ser = MnovaFramework.Serialization.instance
        self.stage = 'asking for the active document'
        doc = get_active(fw)
        if doc_id(doc) in self.temp_docs:
            raise RuntimeError("This tab is a temporary copy. Click YOUR document tab, "
                               "then your spectrum page, and try again.")
        pages = list(val(doc.pages))
        idx = int(val(doc.currentPageIndex))
        label = page_label(pages[idx])
        tab = selected_tab_text()
        back_to = tab
        self.say("Working on: %s, page %d (%s) ..." % (tab, idx + 1, label))

        with tempfile.TemporaryDirectory(prefix="nmr_embed_") as tmp:
            # 1. JPEG of the current page
            jpg = os.path.join(tmp, "page.jpg").replace("\\", "/")
            err = ser.saveAs(jpg, "jpg")
            if err != 0 or not os.path.exists(jpg):
                raise RuntimeError("MNova could not make the JPEG (code %s)" % err)
            src = open(jpg, "rb").read()

            # 2. temporary copy of the document
            full = os.path.join(tmp, "full.mnova").replace("\\", "/")
            err = doc.save(full, aSetNewName=False)
            if err != 0 or not os.path.exists(full):
                raise RuntimeError("Could not save a copy of the document (code %s)" % err)

            # 3. open the copy, keep only the chosen page
            self.stage = 'opening the temporary copy'
            ok = ser.open(full)
            cdoc = get_active(fw, not_id=doc_id(doc))
            self.stage = 'cutting the other pages'
            if (not ok) or doc_id(cdoc) == doc_id(doc):
                raise RuntimeError("Could not open the temporary copy.")
            self.temp_docs.add(doc_id(cdoc))
            cpages = list(val(cdoc.pages))
            if len(cpages) != len(pages):
                raise RuntimeError("Copy has %d pages, expected %d." % (len(cpages), len(pages)))
            others = [p for i, p in enumerate(cpages) if i != idx]
            if others:
                try:
                    cdoc.deletePages(others)
                except Exception:
                    cdoc.deletePages([i for i in range(len(cpages)) if i != idx])
            if int(val(cdoc.pageCount)) != 1:
                raise RuntimeError("Copy still has %s pages." % val(cdoc.pageCount))

            # 4. save the one-page document
            one = os.path.join(tmp, "one.mnova").replace("\\", "/")
            err = cdoc.save(one, aSetNewName=False)
            if err != 0 or not os.path.exists(one):
                raise RuntimeError("Could not save the one-page file (code %s)" % err)
            payload = open(one, "rb").read()
            # the temporary tab is not needed any more: close it (no saving), back to your tab
            self.stage = 'closing the temporary tab'
            closed = close_temp_tab(fw, doc_id(cdoc), back_to)

        # 5. write the picture
        data, packed_len = embed_in_jpeg(src, payload)
        if to_clipboard:     # a copy in the temporary folder only: the clipboard needs a file to point to
            folder = os.path.join(tempfile.gettempdir(), "nmr_clipboard")
        else:
            folder = self.target_dir
        os.makedirs(folder, exist_ok=True)
        out = os.path.join(folder, safe_name(label) + "_with_data.jpg")
        open(out, "wb").write(data)
        same = read_back(open(out, "rb").read()) == payload
        where = "Prepared for the clipboard" if to_clipboard else "Saved: " + out
        msg = "%s\nOne spectrum (page %d). Hidden data %d KB. Check OK: %s" % (
            where, idx + 1, packed_len // 1024, same)
        if not closed:
            msg += ("\nPlease close the small 'full' tab yourself (click its X, then press No). "
                    "Do not save it.")
        self.say(msg)
        return out

    def closeEvent(self, event):
        event.accept()
        del sys._nmr_embed_window
        super().closeEvent(event)

def main():
    _miss= object()
    win = getattr(sys, "_nmr_embed_window", _miss)
    if win is not _miss:
        win.show()
        win.raise_()
        win.activateWindow()
        print("Embed script already loaded. Brining it to front")
    else:
        win = EmbedWindow()
        win.show()
        sys._nmr_embed_window = win  # keep the window alive so we can have a singleton
        print("Window is open. Click your spectrum page in MNova, then press a button.")

if __name__ == "__main__":
    main()
