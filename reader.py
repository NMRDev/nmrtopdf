# reader.py - Read NMR data from JPEG pictures inside a PDF file.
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
Step 12c: NMR PDF reader. Reads EVERY picture of the PDF that holds a spectrum,
also PDFs saved by step10a (it uses the newest version of each picture).
Click a spectrum in the list: the JPEG picture it came from is shown, so you know which one it is.
Then press KEEP or APPEND.
Run in MNova: Tools > Run Script. Then choose a PDF in the window.
"""
import os, sys, time, struct, hashlib, zlib, base64, re, tempfile
import MnovaFramework
import MnovaDocument      # needed: teaches Python what a document is
import MnovaNMR
from PySide6 import QtWidgets, QtCore
from PySide6.QtGui import QPixmap


# ---- PDF / JPEG tools (same code as step10a)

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


def read_all_from_pdf(path):
    """Return a list of (picture number, .mnova bytes) for every picture that holds a spectrum.
    Uses the NEWEST version of each picture (needed for PDFs saved by the injector)."""
    pdf = open(path, "rb").read()
    imgs = scan_images(pdf)
    if not imgs:
        raise RuntimeError("No JPEG picture found in this PDF")
    found, bad = [], 0
    for n, im in enumerate(imgs, 1):
        try:
            data = read_payload(im.jpeg)
        except Exception:
            bad += 1
            continue
        if data is not None:
            found.append((n, data, im.jpeg))
    if not found:
        if bad:
            raise RuntimeError("Hidden data is damaged (check number does not match)")
        raise RuntimeError("No hidden data found in the %d picture(s) of this PDF." % len(imgs))
    return found


def val(x):
    return x() if callable(x) else x


def selected_tab_text():
    """Name of the document tab that is selected on the screen (without the * mark)."""
    try:
        app = QtWidgets.QApplication.instance()
        for x in app.allWidgets():
            if isinstance(x, QtWidgets.QTabBar) and x.count() > 1 and x.currentIndex() >= 0:
                return x.tabText(x.currentIndex()).rstrip("*").strip()
    except Exception:
        pass
    return None


def page_label(index, page):
    """Short text for the list: the titles of the items on the page."""
    titles = []
    try:
        for it in page.items():
            try:
                t = str(it.title(True))
            except Exception:
                t = str(val(it.name))
            if t and t not in titles:
                titles.append(t)
    except Exception:
        pass
    return "Page %d: %s" % (index + 1, " | ".join(titles) if titles else "(empty)")


class DropWindow(QtWidgets.QWidget):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("NMR PDF reader")
        self.setAcceptDrops(True)
        # use qt tool flag to do not block dialogs
        self.setWindowFlag(QtCore.Qt.WindowType.Tool, True)
        self.resize(520, 700)
        self.page_pic = []
        self.source_doc = None
        self.target_doc = None
        self.pages = []
        self.sources = set()        # documents opened by this window (never used as target)
        self.target_name = None

        lay = QtWidgets.QVBoxLayout(self)
        self.drop = QtWidgets.QLabel("Drop a PDF here")
        self.drop.setAlignment(QtCore.Qt.AlignCenter)
        self.drop.setMinimumHeight(90)
        self.drop.setFrameStyle(QtWidgets.QFrame.Box | QtWidgets.QFrame.Plain)
        self.drop.setStyleSheet("font-size: 15px; color: #555;")
        browse = QtWidgets.QPushButton("Or click here to choose a PDF...")
        browse.clicked.connect(self.choose_pdf)
        self.list = QtWidgets.QListWidget()
        self.list.currentRowChanged.connect(self.show_picture)
        self.preview = QtWidgets.QLabel("The picture of the selected spectrum will be shown here.")
        self.preview.setAlignment(QtCore.Qt.AlignCenter)
        self.preview.setMinimumHeight(260)
        self.preview.setFrameStyle(QtWidgets.QFrame.Box | QtWidgets.QFrame.Plain)
        self.preview.setStyleSheet("color: #666;")
        self.btn_new = QtWidgets.QPushButton("KEEP selected spectra as a NEW document")
        self.btn_add = QtWidgets.QPushButton("APPEND selected spectra to the current document")
        self.btn_new.clicked.connect(self.make_new)
        self.btn_add.clicked.connect(self.append_to_active)
        self.target_label = QtWidgets.QLabel("Current document (for APPEND): (none yet)")
        self.target_label.setStyleSheet("color: #444;")
        self.status = QtWidgets.QLabel("Waiting for a PDF.")
        self.status.setWordWrap(True)
        for w in (self.drop, browse, self.list, self.preview, self.btn_new, self.btn_add, self.target_label, self.status):
            lay.addWidget(w)
        self.btn_new.setEnabled(False)
        self.btn_add.setEnabled(False)

    # ---- drag and drop ----
    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls() and any(u.toLocalFile().lower().endswith(".pdf") for u in e.mimeData().urls()):
            e.acceptProposedAction()

    def dropEvent(self, e):
        for u in e.mimeData().urls():
            p = u.toLocalFile()
            if p.lower().endswith(".pdf"):
                self.load_pdf(p)
                break

    def choose_pdf(self):
        start = os.path.join(os.path.expanduser("~"), "Desktop")
        p, _ = QtWidgets.QFileDialog.getOpenFileName(self, "Choose a PDF", start, "PDF files (*.pdf)")
        if p:
            self.load_pdf(p)

    # ---- reading the PDF ----
    def load_pdf(self, path):
        fw = MnovaFramework.Framework.instance
        try:
            found = read_all_from_pdf(path)
        except Exception as ex:
            self.status.setText("Error: %s" % ex)
            return
        try:                                         # the working document = active one, if we did not open it
            cur = fw.activeDocument
            if cur is not None and val(cur.uuid) not in self.sources:
                self.target_doc = cur
                self.target_name = selected_tab_text()
        except Exception:
            pass
        base = os.path.splitext(os.path.basename(path))[0]
        tmpdir = tempfile.mkdtemp(prefix="nmr_pdf_")
        self.source_doc = None
        self.page_pic = []                           # for each page: the JPEG it came from
        for k, (picno, data, jpeg) in enumerate(found):
            mpath = os.path.join(tmpdir, "%s_picture%d.mnova" % (base, picno))
            with open(mpath, "wb") as f:
                f.write(data)
            before_id = None
            if self.source_doc is not None:
                before_id = str(val(fw.activeDocument.uuid))
            ok = MnovaFramework.Serialization.instance.open(mpath.replace("\\", "/"))
            if not ok:
                self.status.setText("MNova could not open the data of picture %d." % picno)
                return
            d = fw.activeDocument
            for _ in range(30):                      # wait until the new document is active
                QtWidgets.QApplication.processEvents()
                d = fw.activeDocument
                if before_id is None or str(val(d.uuid)) != before_id:
                    break
                time.sleep(0.1)
            try:
                self.sources.add(val(d.uuid))
            except Exception:
                pass
            if self.source_doc is None:
                self.source_doc = d
                self.page_pic += [jpeg] * len(list(d.pages()))
            else:                                    # more pictures: collect their pages in the first document
                for p in d.pages():
                    newp = self.source_doc.addPage()
                    for it in p.items():
                        newp.addItem(it)
                    self.page_pic.append(jpeg)
        try:
            for fn in os.listdir(tmpdir):
                os.remove(os.path.join(tmpdir, fn))
            os.rmdir(tmpdir)
        except Exception:
            pass
        self.fill_list()
        self.show_target()
        self.status.setText("Found %d picture(s) with data, %d spectra in %s. Click a spectrum to see its picture." % (len(found), len(self.pages), os.path.basename(path)))

    def show_target(self):
        if self.target_doc is None:
            self.target_label.setText("Current document (for APPEND): (none - open a document first)")
        else:
            self.target_label.setText("Current document (for APPEND): %s" % (self.target_name or os.path.basename(str(val(self.target_doc.name)))))

    def fill_list(self):
        self.list.clear()
        self.pages = list(self.source_doc.pages())
        for i, p in enumerate(self.pages):
            item = QtWidgets.QListWidgetItem(page_label(i, p))
            item.setFlags(item.flags() | QtCore.Qt.ItemIsUserCheckable)
            item.setCheckState(QtCore.Qt.Checked)
            self.list.addItem(item)
        self.btn_new.setEnabled(bool(self.pages))
        self.btn_add.setEnabled(bool(self.pages) and self.target_doc is not None)
        if self.pages:
            self.list.setCurrentRow(0)
        else:
            self.preview.setPixmap(QPixmap())
            self.preview.setText("No spectrum left.")

    def show_picture(self, row):
        """Show the JPEG picture that the highlighted spectrum came from."""
        try:
            if row < 0 or row >= len(self.page_pic):
                return
            pm = QPixmap()
            if pm.loadFromData(self.page_pic[row]):
                w = max(self.preview.width() - 8, 200)
                h = max(self.preview.height() - 8, 150)
                self.preview.setPixmap(pm.scaled(w, h, QtCore.Qt.KeepAspectRatio,
                                                 QtCore.Qt.SmoothTransformation))
            else:
                self.preview.setText("(the picture cannot be shown)")
        except Exception:
            pass

    def checked_pages(self):
        return [self.pages[i] for i in range(self.list.count())
                if self.list.item(i).checkState() == QtCore.Qt.Checked]

    # ---- the two options ----
    def make_new(self):
        keep = self.checked_pages()
        if not keep:
            self.status.setText("Select at least one spectrum.")
            return
        drop = [p for p in self.pages if all(p is not k for k in keep)]
        kept_pics = [self.page_pic[i] for i in range(len(self.pages))
                     if i < len(self.page_pic) and self.list.item(i).checkState() == QtCore.Qt.Checked]
        try:
            if drop:
                self.source_doc.deletePages(drop)
        except Exception as ex:
            self.status.setText("Error while removing the other pages: %s" % ex)
            return
        self.page_pic = kept_pics
        self.fill_list()
        self.status.setText("Done. The new document has %d page(s)." % len(self.pages))

    def append_to_active(self):
        keep = self.checked_pages()
        if not keep:
            self.status.setText("Select at least one spectrum.")
            return
        tgt = self.target_doc
        try:
            before = val(tgt.pageCount)
            for p in keep:
                newp = tgt.addPage()
                for it in p.items():
                    newp.addItem(it)
            after = val(tgt.pageCount)
            try:
                MnovaFramework.Framework.instance.requestUiUpdate()
            except Exception:
                pass
            self.status.setText("Pages in '%s': before %d, after %d. Please look at that tab."
                                % (self.target_name or val(tgt.name), before, after))
        except Exception as ex:
            self.status.setText("Append failed: %s" % ex)

    def closeEvent(self, event):
        event.accept()
        del sys._nmr_pdf_window
        super().closeEvent(event)

def main():
    _miss= object()
    win = getattr(sys, "_nmr_pdf_window", _miss)
    if win is not _miss:
        print(win)
        win.show()
        #bring it to the front and activate
        win.raise_()
        win.activateWindow()
        print("PDF reader script already loaded. Brining it to front")
    else:
        win = DropWindow()
        win.show()
        sys._nmr_pdf_window = win  # keep the window alive so we can have a singleton
        print("Window is open. Click your spectrum page in MNova, then press a button.")

if __name__ == "__main__":
    main()
