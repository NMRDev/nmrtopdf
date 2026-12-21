# injecter.py - Inject NMR data into existing JPEG pictures inside a PDF file.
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
Step 12b: NMR PDF injector (Armando's idea).
Put a spectrum into a picture that is ALREADY inside a PDF (for example a PDF made
with LibreOffice or Word). The pixels are not changed. A NEW PDF is saved.

How to use (in MNova):
 1. Run this script (Tools > Run Script). A window appears.
 2. Choose the PDF. The JPEG pictures of the PDF are listed.
 3. Click a picture in the list.
 4. In MNova click your own document tab and the spectrum page. Press
    "Link the current MNova page to the selected picture".
 5. Repeat for other pictures. Then press "Save as a NEW PDF".
Each link opens a small temporary tab ('full') and closes it again by itself, without saving.
"""

import re
import zlib
import base64
import hashlib
import struct

EXT_TAG = b"http://ns.adobe.com/xmp/extension/\x00"
XAP_TAG = b"http://ns.adobe.com/xap/1.0/\x00"


# =============================================================== JPEG helpers
def jpeg_segments(data):
    """Yield (marker, start, end) for every segment before the scan data (SOS)."""
    if data[:2] != b"\xff\xd8":
        raise ValueError("not a JPEG")
    pos = 2
    n = len(data)
    while pos + 4 <= n and data[pos] == 0xFF:
        marker = data[pos + 1]
        if marker == 0xDA:          # start of scan: image data follows
            return
        if marker == 0xFF:          # fill byte
            pos += 1
            continue
        if marker in (0x01,) or 0xD0 <= marker <= 0xD9:
            pos += 2
            continue
        length = struct.unpack(">H", data[pos + 2:pos + 4])[0]
        yield marker, pos, pos + 2 + length
        pos += 2 + length


def jpeg_size(data):
    for marker, s, e in jpeg_segments(data):
        if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):
            h, w = struct.unpack(">HH", data[s + 5:s + 9])
            return w, h
    return None, None


def _is_xmp_segment(data, marker, s, e):
    if marker != 0xE1:
        return False
    body = data[s + 4:e]
    return body.startswith(XAP_TAG) or body.startswith(EXT_TAG)


def read_payload(jpeg):
    """Return the hidden bytes (the one-page .mnova) or None. Checks the MD5 code."""
    parts = {}
    guid = None
    for marker, s, e in jpeg_segments(jpeg):
        if marker == 0xE1:
            body = jpeg[s + 4:e]
            if body.startswith(EXT_TAG):
                b = body[len(EXT_TAG):]
                guid = b[:32]
                parts[struct.unpack(">II", b[32:40])[1]] = b[40:]
    if not parts:
        return None
    got = b"".join(parts[k] for k in sorted(parts))
    if guid is not None and hashlib.md5(got).hexdigest().upper().encode() != guid:
        raise ValueError("MD5 check failed")
    m = re.search(rb"<nmr:mnova>(.*?)</nmr:mnova>", got, re.S)
    if not m:
        return None
    return zlib.decompress(base64.b64decode(m.group(1)))


def add_payload(jpeg, payload):
    """Return a new JPEG = same picture + hidden data. Old XMP data are replaced."""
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

    new = app1(XAP_TAG + main)
    CH = 65000
    for off in range(0, len(ext), CH):
        new += app1(EXT_TAG + guid + struct.pack(">II", len(ext), off) + ext[off:off + CH])

    # keep the leading JFIF / Exif segments first, then our data, then the rest
    segs = list(jpeg_segments(jpeg))
    head_end = 2
    for marker, s, e in segs:
        is_jfif = marker == 0xE0
        is_exif = marker == 0xE1 and jpeg[s + 4:s + 10] == b"Exif\x00\x00"
        if (is_jfif or is_exif) and s == head_end:
            head_end = e
        else:
            break
    out = [jpeg[:head_end], new]
    pos = head_end
    for marker, s, e in segs:
        if s < head_end:
            continue
        if _is_xmp_segment(jpeg, marker, s, e):
            out.append(jpeg[pos:s])
            pos = e
    out.append(jpeg[pos:])
    return b"".join(out)


def strip_payload(jpeg):
    """JPEG without our XMP segments (used for tests)."""
    out, pos = [], 2
    out.append(jpeg[:2])
    for marker, s, e in jpeg_segments(jpeg):
        if _is_xmp_segment(jpeg, marker, s, e):
            out.append(jpeg[pos:s])
            pos = e
    out.append(jpeg[pos:])
    return b"".join(out)


# ================================================================ PDF helpers
_OBJ_RE = re.compile(rb"(?<![0-9])(\d{1,10})[ \t\r\n]+(\d{1,5})[ \t\r\n]+obj\b")


def _dict_end(data, pos):
    """data[pos:pos+2] == b'<<'. Return the index just after the matching '>>'."""
    depth = 0
    i = pos
    n = len(data)
    while i < n:
        c = data[i]
        if c == 0x3C and data[i:i + 2] == b"<<":        # <<
            depth += 1
            i += 2
        elif c == 0x3E and data[i:i + 2] == b">>":      # >>
            depth -= 1
            i += 2
            if depth == 0:
                return i
        elif c == 0x28:                                 # ( string )
            level = 1
            i += 1
            while i < n and level:
                if data[i] == 0x5C:
                    i += 2
                    continue
                if data[i] == 0x28:
                    level += 1
                elif data[i] == 0x29:
                    level -= 1
                i += 1
        elif c == 0x3C:                                 # < hex string >
            j = data.find(b">", i)
            i = j + 1 if j != -1 else n
        else:
            i += 1
    raise ValueError("unterminated dictionary")


def _resolve_int(data, objnum):
    pat = re.compile(rb"(?<![0-9])%d[ \t\r\n]+\d+[ \t\r\n]+obj[ \t\r\n]*(\d+)[ \t\r\n]*endobj" % objnum)
    last = None
    for m in pat.finditer(data):
        last = m
    return int(last.group(1)) if last else None


class PdfImage:
    pass


def scan_images(pdf):
    """List the JPEG (DCTDecode) pictures of the PDF (latest version of each object)."""
    found = {}
    for m in _OBJ_RE.finditer(pdf):
        obj, gen = int(m.group(1)), int(m.group(2))
        p = m.end()
        while p < len(pdf) and pdf[p] in b" \t\r\n":
            p += 1
        if pdf[p:p + 2] != b"<<":
            found[obj] = None            # a later non-dictionary object hides older ones
            continue
        try:
            dend = _dict_end(pdf, p)
        except ValueError:
            continue
        q = dend
        while q < len(pdf) and pdf[q] in b" \t\r\n":
            q += 1
        if pdf[q:q + 6] != b"stream":
            found[obj] = None
            continue
        d = pdf[p:dend]
        if not re.search(rb"/Subtype\s*/Image", d):
            found[obj] = None
            continue
        if not re.search(rb"/Filter\s*(/DCTDecode|/DCT(?![A-Za-z])|\[\s*/DCTDecode\s*\])", d):
            found[obj] = None
            continue
        s = q + 6
        if pdf[s:s + 2] == b"\r\n":
            s += 2
        elif pdf[s:s + 1] in (b"\n", b"\r"):
            s += 1
        L = None
        lm = re.search(rb"/Length\s+(\d+)(?:\s+(\d+)\s+R)?", d)
        if lm:
            L = int(lm.group(1)) if lm.group(2) is None else _resolve_int(pdf, int(lm.group(1)))
        e = None
        if L is not None and pdf[s:s + 2] == b"\xff\xd8" and \
                re.match(rb"[ \t\r\n]*endstream", pdf[s + L:s + L + 20]):
            e = s + L
        if e is None:
            e = pdf.find(b"endstream", s)
            if e == -1:
                continue
            if pdf[e - 2:e] == b"\r\n":
                e -= 2
            elif pdf[e - 1:e] in (b"\n", b"\r"):
                e -= 1
        jpg = pdf[s:e]
        if jpg[:2] != b"\xff\xd8":
            found[obj] = None
            continue
        im = PdfImage()
        im.obj, im.gen = obj, gen
        im.dict_start, im.dict_end = p, dend
        im.stream_start, im.stream_end = s, e
        im.dict = d
        im.jpeg = jpg
        im.width, im.height = jpeg_size(jpg)
        try:
            im.has_data = read_payload(jpg) is not None
        except Exception:
            im.has_data = False
        found[obj] = im
    return [v for k, v in sorted(found.items()) if v is not None]


def _trailer_info(pdf):
    """Return (prev_offset, kind, keys) for the last cross-reference section."""
    tail = pdf[-2048:]
    m = None
    for m in re.finditer(rb"startxref[ \t\r\n]+(\d+)", tail):
        pass
    if m is None:
        raise ValueError("startxref not found")
    prev = int(m.group(1))
    if pdf[prev:prev + 4] == b"xref":
        t = pdf.find(b"trailer", prev)
        p = pdf.find(b"<<", t)
        kind = "table"
    else:
        mo = _OBJ_RE.match(pdf, prev)
        if not mo:
            raise ValueError("bad xref offset")
        p = pdf.find(b"<<", mo.end())
        kind = "stream"
    d = pdf[p:_dict_end(pdf, p)]
    if b"/Encrypt" in d:
        raise ValueError("encrypted PDF files are not supported")
    keys = {}
    sm = re.search(rb"/Size\s+(\d+)", d)
    keys["size"] = int(sm.group(1))
    rm = re.search(rb"/Root\s+(\d+\s+\d+\s+R)", d)
    keys["root"] = rm.group(1)
    im = re.search(rb"/Info\s+(\d+\s+\d+\s+R)", d)
    keys["info"] = im.group(1) if im else None
    idm = re.search(rb"/ID\s*\[\s*(<[0-9A-Fa-f]*>|\((?:\\.|[^\\)])*\))\s*(<[0-9A-Fa-f]*>|\((?:\\.|[^\\)])*\))\s*\]", d)
    keys["id"] = idm.group(0) if idm else None
    return prev, kind, keys


def replace_image(pdf, image, new_jpeg):
    """Return a new PDF in which `image` (from scan_images) has the bytes `new_jpeg`."""
    prev, kind, k = _trailer_info(pdf)
    d = re.sub(rb"/Length\s+\d+(?:\s+\d+\s+R)?", b"/Length %d" % len(new_jpeg), image.dict, count=1)
    out = bytearray(pdf)
    if not out.endswith((b"\n", b"\r")):
        out += b"\n"
    obj_off = len(out)
    out += b"%d %d obj\n" % (image.obj, image.gen) + d + b"\nstream\n" + new_jpeg + b"\nendstream\nendobj\n"

    if kind == "table":
        xref_off = len(out)
        out += b"xref\n%d 1\n%010d %05d n \n" % (image.obj, obj_off, image.gen)
        tr = b"trailer\n<< /Size %d /Root %s /Prev %d" % (k["size"], k["root"], prev)
        if k["info"]:
            tr += b" /Info " + k["info"]
        if k["id"]:
            tr += b" " + k["id"]
        out += tr + b" >>\nstartxref\n%d\n%%%%EOF\n" % xref_off
    else:
        xs_obj = k["size"]
        xs_off = len(out)
        entries = struct.pack(">BIH", 1, obj_off, image.gen) + struct.pack(">BIH", 1, xs_off, 0)
        idx = b"[%d 1 %d 1]" % (image.obj, xs_obj) if image.obj != xs_obj else b"[%d 1]" % xs_obj
        dd = (b"<< /Type /XRef /Size %d /W [1 4 2] /Index %s /Root %s /Prev %d /Length %d"
              % (xs_obj + 1, idx, k["root"], prev, len(entries)))
        if k["info"]:
            dd += b" /Info " + k["info"]
        if k["id"]:
            dd += b" " + k["id"]
        dd += b" >>"
        out += b"%d 0 obj\n" % xs_obj + dd + b"\nstream\n" + entries + b"\nendstream\nendobj\n"
        out += b"startxref\n%d\n%%%%EOF\n" % xs_off
    return bytes(out)


# =====================================================================
#  MNova window
# =====================================================================
import os, sys, time, tempfile, traceback
import MnovaFramework
import MnovaDocument      # needed: teaches Python what a document is
import MnovaNMR
from PySide6.QtWidgets import (QApplication, QWidget, QVBoxLayout, QLabel, QPushButton,
                               QTabBar, QFileDialog, QListWidget, QListWidgetItem,
                               QMessageBox, QAbstractButton)
from PySide6.QtCore import Qt, QSize, QTimer
from PySide6.QtGui import QPixmap, QIcon


def val(x):
    return x() if callable(x) else x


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


def selected_tab_text():
    for w in QApplication.instance().allWidgets():
        if isinstance(w, QTabBar) and w.count() > 1 and w.isVisible():
            return w.tabText(w.currentIndex())
    return "(unknown)"


def get_active(fw, not_id=None, tries=30):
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


class InjectWindow(QWidget):
    def __init__(self):
        super().__init__()
        self.temp_docs = set()
        self.pdf_path = None
        self.pdf = None
        self.images = []
        self.links = {}              # object number -> (payload bytes, label, page number)
        self.setWindowTitle("NMR PDF injector: put spectra into pictures of a PDF")
        # use qt tool flag to do not block dialogs
        self.setWindowFlag(Qt.WindowType.Tool, True)
        self.resize(560, 560)
        lay = QVBoxLayout(self)
        t1 = QLabel("Step 1. Choose the PDF.")
        lay.addWidget(t1)
        b1 = QPushButton("Choose PDF...")
        b1.clicked.connect(self.choose_pdf)
        lay.addWidget(b1)
        self.pdf_label = QLabel("(no PDF yet)")
        self.pdf_label.setWordWrap(True)
        lay.addWidget(self.pdf_label)
        lay.addWidget(QLabel("Step 2. Click ONE picture in this list."))
        self.lst = QListWidget()
        self.lst.setIconSize(QSize(110, 80))
        lay.addWidget(self.lst, 1)
        lay.addWidget(QLabel("Step 3. In MNova click the spectrum page of your document. "
                             "Then press this button."))
        b2 = QPushButton("Link the current MNova page to the selected picture")
        b2.clicked.connect(self.link_page)
        lay.addWidget(b2)
        b3 = QPushButton("Remove the link of the selected picture")
        b3.clicked.connect(self.unlink)
        lay.addWidget(b3)
        lay.addWidget(QLabel("Step 4. Repeat steps 2 and 3 for other pictures, then save."))
        b4 = QPushButton("Save as a NEW PDF (the original is not changed)")
        b4.clicked.connect(self.save_pdf)
        lay.addWidget(b4)
        self.status = QLabel("")
        self.status.setWordWrap(True)
        lay.addWidget(self.status)

    def say(self, text):
        self.status.setText(text)
        print(text)
        QApplication.processEvents()

    # ---- pdf
    def choose_pdf(self):
        start = getattr(sys, "_nmr_pdf_dir", os.path.expanduser("~"))
        p, _ = QFileDialog.getOpenFileName(self, "Choose the PDF", start, "PDF (*.pdf)")
        if not p:
            return
        sys._nmr_pdf_dir = os.path.dirname(p)
        try:
            self.pdf = open(p, "rb").read()
            self.pdf_path = p
            self.images = scan_images(self.pdf)
            self.links = {}
            self.pdf_label.setText(p)
            self.refresh()
            if not self.images:
                self.say("No JPEG pictures found in this PDF.")
            else:
                self.say("%d JPEG picture(s) found." % len(self.images))
        except Exception as e:
            traceback.print_exc()
            self.say("ERROR: %s" % e)

    def refresh(self):
        row = self.lst.currentRow()
        self.lst.clear()
        for n, im in enumerate(self.images, 1):
            txt = "Picture %d  (object %d)   %s x %s px   %d KB" % (
                n, im.obj, im.width, im.height, len(im.jpeg) // 1024)
            if im.has_data:
                txt += "\n   already has a spectrum inside"
            if im.obj in self.links:
                txt += "\n   LINKED: %s (page %d)" % (self.links[im.obj][1], self.links[im.obj][2])
            it = QListWidgetItem(txt)
            pm = QPixmap()
            if pm.loadFromData(im.jpeg):
                it.setIcon(QIcon(pm.scaled(110, 80, Qt.KeepAspectRatio, Qt.SmoothTransformation)))
            self.lst.addItem(it)
        if 0 <= row < self.lst.count():
            self.lst.setCurrentRow(row)

    def selected_image(self):
        r = self.lst.currentRow()
        if r < 0 or r >= len(self.images):
            raise RuntimeError("Click a picture in the list first.")
        return self.images[r]

    def unlink(self):
        try:
            im = self.selected_image()
            self.links.pop(im.obj, None)
            self.refresh()
            self.say("Link removed.")
        except Exception as e:
            self.say("ERROR: %s" % e)

    # ---- link a page (same flow as the embed window: one page only)
    def link_page(self):
        try:
            im = self.selected_image()
            payload, label, idx = self.make_payload()
            self.links[im.obj] = (payload, label, idx + 1)
            self.refresh()
            msg = ("Linked: %s (page %d) -> picture object %d. Hidden data will be %d KB."
                   % (label, idx + 1, im.obj, len(payload) // 1024))
            if not getattr(self, "closed", True):
                msg += "\nPlease close the small 'full' tab yourself (click its X, press No). Do not save it."
            self.say(msg)
        except Exception as e:
            traceback.print_exc()
            self.say("ERROR (stage: %s): %s" % (getattr(self, "stage", "?"), e))

    def make_payload(self):
        fw = MnovaFramework.Framework.instance
        ser = MnovaFramework.Serialization.instance
        self.stage = "asking for the active document"
        doc = get_active(fw)
        if doc_id(doc) in self.temp_docs:
            raise RuntimeError("This tab is a temporary copy. Click YOUR document tab, "
                               "then your spectrum page, and try again.")
        pages = list(val(doc.pages))
        idx = int(val(doc.currentPageIndex))
        label = page_label(pages[idx])
        back_to = selected_tab_text()
        self.say("Working on: %s, page %d (%s) ..." % (back_to, idx + 1, label))
        with tempfile.TemporaryDirectory(prefix="nmr_inject_") as tmp:
            full = os.path.join(tmp, "full.mnova").replace("\\", "/")
            err = doc.save(full, aSetNewName=False)
            if err != 0 or not os.path.exists(full):
                raise RuntimeError("Could not save a copy of the document (code %s)" % err)
            self.stage = "opening the temporary copy"
            ok = ser.open(full)
            cdoc = get_active(fw, not_id=doc_id(doc))
            if (not ok) or doc_id(cdoc) == doc_id(doc):
                raise RuntimeError("Could not open the temporary copy.")
            self.temp_docs.add(doc_id(cdoc))
            self.stage = "cutting the other pages"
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
            one = os.path.join(tmp, "one.mnova").replace("\\", "/")
            err = cdoc.save(one, aSetNewName=False)
            if err != 0 or not os.path.exists(one):
                raise RuntimeError("Could not save the one-page file (code %s)" % err)
            payload = open(one, "rb").read()
            self.stage = "closing the temporary tab"
            self.closed = close_temp_tab(fw, doc_id(cdoc), back_to)
            return payload, label, idx

    # ---- save
    def save_pdf(self):
        try:
            if not self.pdf:
                raise RuntimeError("Choose a PDF first.")
            if not self.links:
                raise RuntimeError("Nothing is linked yet.")
            base, ext = os.path.splitext(self.pdf_path)
            p, _ = QFileDialog.getSaveFileName(self, "Save the NEW PDF as", base + "_with_data.pdf",
                                               "PDF (*.pdf)")
            if not p:
                return
            if os.path.abspath(p) == os.path.abspath(self.pdf_path):
                raise RuntimeError("Choose a NEW file name. The original must not be replaced.")
            new = self.pdf
            for obj, (payload, label, page) in self.links.items():
                cur = [i for i in scan_images(new) if i.obj == obj][0]
                new = replace_image(new, cur, add_payload(cur.jpeg, payload))
            open(p, "wb").write(new)
            # check: read the new file again
            chk = open(p, "rb").read()
            good = 0
            for obj, (payload, label, page) in self.links.items():
                im = [i for i in scan_images(chk) if i.obj == obj][0]
                if read_payload(im.jpeg) == payload:
                    good += 1
            self.say("Saved: %s\nCheck: %d of %d spectra read back OK." % (p, good, len(self.links)))
        except Exception as e:
            traceback.print_exc()
            self.say("ERROR: %s" % e)

def main():
    _miss= object()
    win = getattr(sys, "_nmr_inject_window", _miss)
    if win is not _miss:
        win.show()
        win.raise_()
        win.activateWindow()
        print("Inject script already loaded. Brining it to front")
    else:
        win = InjectWindow()
        win.show()
        sys._nmr_inject_window = win  # keep the window alive so we can have a singleton
        print("Window is open. Click your spectrum page in MNova, then press a button.")

if __name__ == "__main__":
    main()
