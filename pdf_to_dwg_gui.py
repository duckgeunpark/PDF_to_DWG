"""
PDF -> DWG converter (GUI).

Pipeline:
    PDF --(pdf_to_dxf.convert_page)--> DXF --(ODA File Converter)--> DWG

A small Tkinter window lets you pick a PDF, choose which pages to convert
(all, or a selection like "1,3,5-7"), pick the output DWG version, and run
the whole pipeline with one button. Each chosen page becomes its own DWG.

Requires (already used by the existing scripts):
    * PyMuPDF (fitz), ezdxf
    * ODA File Converter (free):
        https://www.opendesign.com/guestfiles/oda_file_converter

Run:
    python pdf_to_dwg_gui.py
"""
import base64
import glob
import os
import queue
import shutil
import subprocess
import sys
import tempfile
import threading
import traceback

APP_NAME = "PDF to DWG Converter"


def resource_path(*parts):
    """Path to a bundled resource, working both as a script and a frozen exe."""
    base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(base, *parts)

import fitz  # PyMuPDF

# Reuse the high-quality PDF->DXF logic that already exists in this project.
from pdf_to_dxf import convert_page

# Optional drag-and-drop support. The app still runs without it.
try:
    from tkinterdnd2 import TkinterDnD, DND_FILES
    _HAS_DND = True
except Exception:
    _HAS_DND = False

DWG_VERSIONS = ["ACAD2018", "ACAD2013", "ACAD2010", "ACAD2007", "ACAD2004",
                "ACAD2000"]
TEXT_MODES = ["auto", "always", "never"]


def find_oda_exe():
    """Locate ODAFileConverter.exe under the default install location."""
    patterns = [
        r"C:\Program Files\ODA\*\ODAFileConverter.exe",
        r"C:\Program Files\ODA\ODAFileConverter*\ODAFileConverter.exe",
        r"C:\Program Files (x86)\ODA\*\ODAFileConverter.exe",
    ]
    for pat in patterns:
        hits = glob.glob(pat)
        if hits:
            # Prefer the highest version (last when sorted).
            return sorted(hits)[-1]
    return None


def parse_pages(spec, page_count):
    """Parse '1,3,5-7' into a sorted list of 1-based page numbers.

    Empty / 'all' -> every page. Out-of-range numbers are ignored.
    """
    spec = (spec or "").strip().lower()
    if spec in ("", "all", "*"):
        return list(range(1, page_count + 1))
    pages = set()
    for part in spec.replace(" ", "").split(","):
        if not part:
            continue
        if "-" in part:
            a, b = part.split("-", 1)
            a, b = int(a), int(b)
            for p in range(min(a, b), max(a, b) + 1):
                pages.add(p)
        else:
            pages.add(int(part))
    return sorted(p for p in pages if 1 <= p <= page_count)


def run_oda(oda_exe, in_dir, out_dir, version, log):
    """Batch-convert every *.DXF in in_dir to DWG in out_dir via ODA."""
    cmd = [oda_exe, in_dir, out_dir, version, "DWG", "0", "1", "*.DXF"]
    log(f"  ODA: {os.path.basename(oda_exe)} -> {version}")
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0:
        log(f"  ! ODA exit code {proc.returncode}")
        if proc.stderr:
            log("  " + proc.stderr.strip())
    return proc.returncode == 0


def is_dxf(path):
    """True if the path looks like a DXF file (by extension)."""
    return os.path.splitext(path or "")[1].lower() == ".dxf"


def convert_dxf(dxf_path, out_dir, version, log):
    """DXF -> DWG via ODA. Returns list with the single produced DWG path."""
    oda_exe = find_oda_exe()
    if not oda_exe:
        raise RuntimeError(
            "ODA File Converter not found.\n"
            "Install it (free) from:\n"
            "https://www.opendesign.com/guestfiles/oda_file_converter")

    os.makedirs(out_dir, exist_ok=True)
    base = os.path.splitext(os.path.basename(dxf_path))[0]

    # Stage the DXF in its own temp dir so ODA only converts this one file.
    stage = tempfile.mkdtemp(prefix="dxf2dwg_")
    try:
        log(f"DXF: {os.path.basename(dxf_path)}")
        # ODA matches "*.DXF"; copy with an upper-case extension to be safe.
        shutil.copy2(dxf_path, os.path.join(stage, f"{base}.DXF"))
        log("Converting DXF -> DWG ...")
        run_oda(oda_exe, stage, out_dir, version, log)
    finally:
        shutil.rmtree(stage, ignore_errors=True)

    dwg = os.path.join(out_dir, f"{base}.dwg")
    return [dwg] if os.path.exists(dwg) else []


def convert(pdf_path, page_spec, out_dir, version, text_mode, keep_dxf, log,
            white_lines=True):
    """Full PDF/DXF -> DWG conversion. Returns list of produced DWG paths."""
    # A DXF input skips the PDF->DXF stage and goes straight to ODA.
    if is_dxf(pdf_path):
        return convert_dxf(pdf_path, out_dir, version, log)

    oda_exe = find_oda_exe()
    if not oda_exe:
        raise RuntimeError(
            "ODA File Converter not found.\n"
            "Install it (free) from:\n"
            "https://www.opendesign.com/guestfiles/oda_file_converter")

    pdf = fitz.open(pdf_path)
    pages = parse_pages(page_spec, pdf.page_count)
    if not pages:
        raise RuntimeError("No valid pages selected.")

    os.makedirs(out_dir, exist_ok=True)
    base = os.path.splitext(os.path.basename(pdf_path))[0]

    # Stage DXF files in a temp dir so ODA only sees the pages we just made.
    stage = tempfile.mkdtemp(prefix="pdf2dwg_")
    try:
        log(f"PDF: {os.path.basename(pdf_path)} "
            f"({pdf.page_count} pages, converting {len(pages)})")
        for i, p in enumerate(pages, 1):
            dxf_name = f"{base}_p{p}.dxf"
            dxf_path = os.path.join(stage, dxf_name)
            log(f"[{i}/{len(pages)}] page {p} -> DXF")
            convert_page(pdf[p - 1], dxf_path, text_mode, white_lines)
            if keep_dxf:
                shutil.copy2(dxf_path, os.path.join(out_dir, dxf_name))

        log("Converting DXF -> DWG ...")
        run_oda(oda_exe, stage, out_dir, version, log)
    finally:
        shutil.rmtree(stage, ignore_errors=True)

    produced = []
    for p in pages:
        dwg = os.path.join(out_dir, f"{base}_p{p}.dwg")
        if os.path.exists(dwg):
            produced.append(dwg)
    return produced


# --------------------------------------------------------------------------
# GUI
# --------------------------------------------------------------------------
def launch_gui():
    import tkinter as tk
    from tkinter import filedialog, messagebox, ttk

    # Make Windows show our own taskbar icon (and group) rather than python's.
    if sys.platform == "win32":
        try:
            import ctypes
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(
                "PDFtoDWGConverter")
        except Exception:
            pass

    root = TkinterDnD.Tk() if _HAS_DND else tk.Tk()
    root.title(APP_NAME)
    root.geometry("660x480")
    root.minsize(660, 480)

    # Window / taskbar / title-bar icon (also applies to child windows).
    ico = resource_path("icon", "favicon.ico")
    if os.path.exists(ico):
        try:
            root.iconbitmap(default=ico)
        except Exception:
            pass
    try:
        imgs = []
        for s in (16, 24, 32, 48, 64, 72, 96, 128):
            p = resource_path("icon", f"icon-{s}x{s}.png")
            if os.path.exists(p):
                imgs.append(tk.PhotoImage(file=p))
        if imgs:
            root.iconphoto(True, *imgs)
            root._icon_imgs = imgs  # keep references alive
    except Exception:
        pass

    # ---- palette / styles -------------------------------------------------
    BG = "#f0f2f7"          # window background
    PANEL = "#ffffff"       # card / panel background
    BORDER = "#d9dee8"      # subtle separators
    DASH = "#9bb0d3"        # drop-zone dashed border
    DROP_BG = "#f5f7fb"     # drop-zone fill
    ACCENT = "#2563eb"      # primary action blue
    ACCENT_DK = "#1d4ed8"   # primary action blue (hover/active)
    MUTED = "#6b7280"       # secondary text
    INK = "#1f2937"         # primary text

    root.configure(background=BG)
    style = ttk.Style()
    try:
        style.theme_use("clam")
    except tk.TclError:
        pass
    style.configure(".", background=BG, foreground=INK)
    style.configure("TFrame", background=BG)
    style.configure("Panel.TFrame", background=PANEL)
    style.configure("TLabel", background=BG, foreground=INK)
    style.configure("Panel.TLabel", background=PANEL, foreground=INK)
    style.configure("Muted.TLabel", background=BG, foreground=MUTED)
    style.configure("PanelMuted.TLabel", background=PANEL, foreground=MUTED)
    style.configure("Heading.TLabel", background=BG, foreground=INK,
                    font=("Segoe UI", 14, "bold"))
    style.configure("Section.TLabel", background=BG, foreground=INK,
                    font=("Segoe UI", 10, "bold"))
    style.configure("Card.TLabel", background=PANEL, foreground=INK)
    style.configure("CardMuted.TLabel", background=PANEL, foreground=MUTED)
    style.configure("TButton", padding=6)
    style.configure("TEntry", padding=4)
    style.configure("TCombobox", padding=4)
    # compact styles for the "save location" row
    style.configure("Save.TButton", padding=3)
    style.configure("Save.TEntry", padding=3)
    style.configure("TCheckbutton", background=BG)
    style.configure("Panel.TCheckbutton", background=PANEL)
    style.configure("TRadiobutton", background=BG)
    style.configure("Accent.Horizontal.TProgressbar",
                    troughcolor="#e9edf4", background=ACCENT,
                    thickness=8, borderwidth=0, relief="flat")

    log_q = queue.Queue()
    preview_imgs = {}  # keep PhotoImage refs alive per preview window

    def log(msg):
        log_q.put(str(msg))

    pdf_var = tk.StringVar()
    out_var = tk.StringVar()
    info_var = tk.StringVar()

    def _size_str(path):
        try:
            n = float(os.path.getsize(path))
        except OSError:
            return ""
        for unit in ("B", "KB", "MB", "GB", "TB"):
            if n < 1024 or unit == "TB":
                return f"{n:.0f}{unit}" if unit == "B" else f"{n:.1f}{unit}"
            n /= 1024.0
        return ""

    def set_pdf(path):
        pdf_var.set(path)
        try:
            if is_dxf(path):
                # DXF has no pages; it converts as a single drawing.
                info_var.set("DXF 도면")
            else:
                d = fitz.open(path)
                info_var.set(f"총 {d.page_count} 페이지")
            # re-grab the save location for the newly loaded file
            out_var.set(os.path.join(os.path.dirname(path), "dwg"))
        except Exception as e:
            info_var.set(f"열 수 없음: {e}")
        refresh_filecard()

    def pick_pdf():
        path = filedialog.askopenfilename(
            title="PDF 또는 DXF 선택",
            filetypes=[("PDF / DXF", "*.pdf *.dxf"), ("PDF", "*.pdf"),
                       ("DXF", "*.dxf"), ("All", "*.*")])
        if path:
            set_pdf(path)

    def clear_pdf():
        pdf_var.set("")
        info_var.set("")
        out_var.set("")  # reset the save location when the file is removed
        refresh_filecard()

    def open_preview():
        path = pdf_var.get().strip()
        if not path or not os.path.isfile(path):
            messagebox.showwarning("확인", "먼저 PDF 또는 DXF 파일을 선택하세요.")
            return
        if is_dxf(path):
            messagebox.showinfo("미리보기", "DXF 파일은 미리보기를 지원하지 않습니다.")
            return
        try:
            doc = fitz.open(path)
        except Exception as e:
            messagebox.showerror("오류", f"PDF를 열 수 없습니다:\n{e}")
            return
        if doc.page_count == 0:
            messagebox.showinfo("미리보기", "페이지가 없습니다.")
            doc.close()
            return

        win = tk.Toplevel(root)
        win.title(f"미리보기 - {os.path.basename(path)}")
        win.geometry("820x880")
        # i: page index, scale: zoom relative to fit (1.0 = fit-to-window),
        # fit: keep fitting to the window, size: last canvas size seen.
        state = {"i": 0, "scale": 1.0, "fit": True, "size": (0, 0)}

        top = ttk.Frame(win, padding=6)
        top.pack(fill="x")
        prev_b = ttk.Button(top, text="◀ 이전")
        prev_b.pack(side="left")
        page_lbl = ttk.Label(top, text="")
        page_lbl.pack(side="left", padx=12)
        next_b = ttk.Button(top, text="다음 ▶")
        next_b.pack(side="left")
        ttk.Separator(top, orient="vertical").pack(
            side="left", fill="y", padx=10)
        ttk.Button(top, text="－", width=3,
                   command=lambda: set_scale(state["scale"] / 1.25)).pack(
            side="left")
        zoom_lbl = ttk.Label(top, text="100%", width=6, anchor="center")
        zoom_lbl.pack(side="left")
        ttk.Button(top, text="＋", width=3,
                   command=lambda: set_scale(state["scale"] * 1.25)).pack(
            side="left")
        ttk.Button(top, text="맞춤", command=lambda: set_scale(None)).pack(
            side="left", padx=(8, 0))

        wrap = ttk.Frame(win)
        wrap.pack(fill="both", expand=True, padx=6, pady=6)
        canvas = tk.Canvas(wrap, background="#3c3c3c", highlightthickness=0)
        vbar = ttk.Scrollbar(wrap, orient="vertical", command=canvas.yview)
        hbar = ttk.Scrollbar(wrap, orient="horizontal", command=canvas.xview)
        canvas.configure(yscrollcommand=vbar.set, xscrollcommand=hbar.set)
        canvas.grid(row=0, column=0, sticky="nsew")
        vbar.grid(row=0, column=1, sticky="ns")
        hbar.grid(row=1, column=0, sticky="ew")
        wrap.rowconfigure(0, weight=1)
        wrap.columnconfigure(0, weight=1)

        def render(hug=False):
            page = doc[state["i"]]
            r = page.rect
            cw, ch = max(canvas.winfo_width(), 1), max(canvas.winfo_height(), 1)
            fit_zoom = (min(cw / r.width, ch / r.height)
                        if r.width > 0 and r.height > 0 else 1.0)
            if state["fit"]:
                state["scale"] = 1.0
            zoom = max(0.02, fit_zoom * state["scale"])
            # cap to ~25 MP so big drawings stay responsive
            mp = (r.width * zoom) * (r.height * zoom)
            if mp > 25_000_000:
                zoom *= (25_000_000 / mp) ** 0.5
            pix = page.get_pixmap(matrix=fitz.Matrix(zoom, zoom))
            img = tk.PhotoImage(
                data=base64.b64encode(pix.tobytes("png")).decode("ascii"))
            preview_imgs[win] = img  # keep reference
            canvas.delete("all")
            x, y = max(0, (cw - pix.width) // 2), max(0, (ch - pix.height) // 2)
            canvas.create_image(x, y, anchor="nw", image=img)
            canvas.configure(scrollregion=(
                0, 0, max(cw, pix.width), max(ch, pix.height)))
            page_lbl.configure(text=f"{state['i'] + 1} / {doc.page_count} 페이지")
            zoom_lbl.configure(text=f"{int(round(state['scale'] * 100))}%")
            prev_b.state(["!disabled"] if state["i"] > 0 else ["disabled"])
            next_b.state(["!disabled"]
                         if state["i"] < doc.page_count - 1 else ["disabled"])

            # Shrink the window to hug the image so there is no gray padding
            # around it (only when fitting, e.g. on open / page change / 맞춤).
            if hug and state["fit"]:
                gap_w, gap_h = cw - pix.width, ch - pix.height
                if gap_w > 2 or gap_h > 2:
                    neww = min(win.winfo_width() - gap_w,
                               win.winfo_screenwidth() - 40)
                    newh = min(win.winfo_height() - gap_h,
                               win.winfo_screenheight() - 80)
                    win.geometry(f"{max(neww, 480)}x{max(newh, 320)}")

        def show(i):
            state["i"] = max(0, min(i, doc.page_count - 1))
            render(hug=True)

        def set_scale(s):
            if s is None:  # fit to window
                state["fit"] = True
                render(hug=True)
            else:
                state["fit"] = False
                state["scale"] = max(0.1, min(s, 8.0))
                render()

        def on_configure(event):
            size = (event.width, event.height)
            if size != state["size"]:
                state["size"] = size
                if state["fit"]:
                    render()

        def on_wheel(event):
            if event.state & 0x0004:  # Ctrl held -> zoom
                set_scale(state["scale"] * (1.25 if event.delta > 0 else 0.8))
            else:                      # plain wheel -> vertical scroll
                canvas.yview_scroll(-1 if event.delta > 0 else 1, "units")

        canvas.bind("<Configure>", on_configure)
        canvas.bind("<MouseWheel>", on_wheel)
        prev_b.configure(command=lambda: show(state["i"] - 1))
        next_b.configure(command=lambda: show(state["i"] + 1))
        win.bind("<Left>", lambda e: show(state["i"] - 1))
        win.bind("<Right>", lambda e: show(state["i"] + 1))

        def on_close():
            doc.close()
            preview_imgs.pop(win, None)
            win.destroy()

        win.protocol("WM_DELETE_WINDOW", on_close)
        # render once the canvas has a real size, then hug it to the image
        win.after(60, lambda: render(hug=True))

    def open_out_dir():
        path = out_var.get().strip()
        if not path:
            messagebox.showinfo("저장 위치", "저장 위치가 비어 있습니다.")
            return
        if not os.path.isdir(path):
            if messagebox.askyesno(
                    "저장 위치",
                    "폴더가 아직 없습니다. 새로 만들고 열까요?\n" + path):
                try:
                    os.makedirs(path, exist_ok=True)
                except Exception as e:
                    messagebox.showerror("오류", f"폴더를 만들 수 없습니다:\n{e}")
                    return
            else:
                return
        try:
            os.startfile(path)
        except Exception as e:
            messagebox.showerror("오류", f"폴더를 열 수 없습니다:\n{e}")

    # control variables shared across panes
    page_mode = tk.StringVar(value="all")
    page_spec_var = tk.StringVar(value="")
    version_var = tk.StringVar(value=DWG_VERSIONS[0])
    text_var = tk.StringVar(value=TEXT_MODES[0])
    keep_var = tk.BooleanVar(value=False)
    white_var = tk.BooleanVar(value=True)

    # ======================================================================
    # Two-pane layout: left = source/file/run/logs, right = options
    # ======================================================================
    outer = ttk.Frame(root, padding=14)
    outer.pack(fill="both", expand=True)
    outer.columnconfigure(0, weight=1)              # left takes remaining space
    outer.columnconfigure(1, weight=0)              # gutter
    outer.columnconfigure(2, weight=0, minsize=270)  # right: fixed width
    outer.rowconfigure(0, weight=1)

    left = ttk.Frame(outer)
    left.grid(row=0, column=0, sticky="new")
    ttk.Frame(outer, width=14).grid(row=0, column=1)  # gutter
    right = ttk.Frame(outer)
    right.grid(row=0, column=2, sticky="new")

    left.columnconfigure(0, weight=1)

    # ---- drop zone (dashed) ----------------------------------------------
    drop = tk.Canvas(left, height=120, width=10, background=DROP_BG,
                     highlightthickness=0, cursor="hand2")
    drop.grid(row=0, column=0, sticky="ew", pady=(0, 12))

    import tkinter.font as tkfont
    drop_title_font = tkfont.Font(family="Segoe UI", size=11, weight="bold")
    drop_sub_font = tkfont.Font(family="Segoe UI", size=9)

    def draw_drop(_e=None):
        drop.delete("all")
        w = drop.winfo_width() or drop.winfo_reqwidth()
        h = drop.winfo_height() or 120
        drop.create_rectangle(4, 4, w - 4, h - 4, outline=DASH, width=2,
                              dash=(6, 4))
        title = "여기로 PDF 또는 DXF를 끌어다 놓으세요"
        sub = "또는 클릭하여 추가"
        tw = max(drop_title_font.measure(title), drop_sub_font.measure(sub))
        icon_w, gap = 24, 12
        group_w = icon_w + gap + tw
        x = max(12, (w - group_w) // 2)   # left edge of the icon+text group
        cy = h // 2
        # play-triangle glyph in a square
        drop.create_rectangle(x, cy - 13, x + icon_w, cy + 13,
                              outline=ACCENT, width=2)
        drop.create_polygon(x + 8, cy - 7, x + 8, cy + 7, x + 18, cy,
                            fill=ACCENT, outline=ACCENT)
        tx = x + icon_w + gap
        drop.create_text(tx, cy - 8, anchor="w", text=title,
                        fill=INK, font=drop_title_font)
        drop.create_text(tx, cy + 12, anchor="w", text=sub,
                        fill=MUTED, font=drop_sub_font)

    drop.bind("<Configure>", draw_drop)
    drop.bind("<Button-1>", lambda e: pick_pdf())

    # ---- file list / card ------------------------------------------------
    listwrap = tk.Frame(left, background=PANEL, highlightbackground=BORDER,
                        highlightthickness=1)
    listwrap.grid(row=1, column=0, sticky="ew", pady=(0, 12))
    listwrap.columnconfigure(0, weight=1)

    filecard = tk.Frame(listwrap, background=PANEL)
    filecard.grid(row=0, column=0, sticky="ew", padx=10, pady=10)
    filecard.columnconfigure(1, weight=1)

    def refresh_filecard():
        for c in filecard.winfo_children():
            c.destroy()
        path = pdf_var.get().strip()
        if not path:
            tk.Label(filecard, text="📄", background=PANEL,
                    foreground="#c3c8d2", font=("Segoe UI", 16)).grid(
                row=0, column=0, rowspan=2, padx=(0, 8))
            tk.Label(filecard, text="선택된 파일이 없습니다.", background=PANEL,
                    foreground=MUTED, font=("Segoe UI", 10, "bold"),
                    anchor="w").grid(row=0, column=1, sticky="w")
            tk.Label(filecard, text="PDF 또는 DXF를 끌어다 놓거나 클릭하여 추가",
                    background=PANEL, foreground=MUTED, anchor="w").grid(
                row=1, column=1, sticky="w")
            return
        tk.Label(filecard, text="📄", background=PANEL,
                font=("Segoe UI", 16)).grid(row=0, column=0, rowspan=2,
                                            padx=(0, 8))
        tk.Label(filecard, text=os.path.basename(path), background=PANEL,
                foreground=INK, font=("Segoe UI", 10, "bold"),
                anchor="w").grid(row=0, column=1, sticky="w")
        meta = _size_str(path)
        if info_var.get():
            meta = f"{meta}   ·   {info_var.get()}" if meta else info_var.get()
        tk.Label(filecard, text=meta or "Ready", background=PANEL,
                foreground=MUTED, anchor="w").grid(row=1, column=1, sticky="w")
        tk.Button(filecard, text="✕", command=clear_pdf,
                 background=PANEL, foreground=MUTED, activebackground="#f3f4f6",
                 activeforeground="#ef4444", relief="flat", borderwidth=0,
                 font=("Segoe UI", 11, "bold"), cursor="hand2",
                 width=2).grid(row=0, column=2, rowspan=2, padx=(8, 0))

    refresh_filecard()

    # ---- action buttons (equal size) -------------------------------------
    BTN_FONT = ("Segoe UI", 11, "bold")
    actions = ttk.Frame(left)
    actions.grid(row=2, column=0, sticky="ew", pady=(0, 12))
    actions.columnconfigure(0, weight=1, uniform="btn")
    actions.columnconfigure(1, weight=1, uniform="btn")

    prev_wrap = tk.Frame(actions, background=BORDER)
    prev_wrap.grid(row=0, column=0, sticky="ew", padx=(0, 5))
    prev_btn = tk.Button(prev_wrap, text="🔍  미리보기", command=open_preview,
                        background="#ffffff", foreground=INK,
                        activebackground="#eef1f6", activeforeground=INK,
                        font=BTN_FONT, relief="flat", borderwidth=0,
                        cursor="hand2", pady=10)
    prev_btn.pack(fill="both", expand=True, padx=1, pady=1)

    run_wrap = tk.Frame(actions, background=ACCENT_DK)
    run_wrap.grid(row=0, column=1, sticky="ew", padx=(5, 0))
    run_btn = tk.Button(run_wrap, text="변환 시작  →", command=lambda: start(),
                       background=ACCENT, foreground="white",
                       activebackground=ACCENT_DK, activeforeground="white",
                       font=BTN_FONT, relief="flat", borderwidth=0,
                       cursor="hand2", pady=10)
    run_btn.pack(fill="both", expand=True, padx=1, pady=1)

    # ---- logs ------------------------------------------------------------
    logbox = tk.LabelFrame(left, text=" 로그 ", background=PANEL, fg=INK,
                          highlightbackground=BORDER, highlightthickness=1,
                          bd=0, font=("Segoe UI", 9, "bold"))
    logbox.grid(row=3, column=0, sticky="nsew")
    logbox.rowconfigure(0, weight=1)
    logbox.columnconfigure(0, weight=1)
    log_txt = tk.Text(logbox, height=10, width=10, wrap="word", relief="flat",
                     background=PANEL, foreground="#374151",
                     font=("Consolas", 9), borderwidth=0)
    log_txt.grid(row=0, column=0, sticky="nsew", padx=8, pady=6)
    sb = ttk.Scrollbar(logbox, command=log_txt.yview)
    sb.grid(row=0, column=1, sticky="ns")
    log_txt.configure(yscrollcommand=sb.set)

    # ======================================================================
    # RIGHT pane: conversion options
    # ======================================================================
    ttk.Label(right, text="변환 옵션", style="Heading.TLabel").pack(
        anchor="w", pady=(0, 12))

    # --- output format (DWG version) ---
    # Inset by the groove's interior padding so every field lines up the same.
    FIELD_PAD = 11
    ttk.Label(right, text="출력 형식 (DWG 버전)", style="Section.TLabel").pack(
        anchor="w", padx=FIELD_PAD)
    ttk.Combobox(right, textvariable=version_var, values=DWG_VERSIONS,
                state="readonly").pack(fill="x", padx=FIELD_PAD, pady=(4, 14))

    # --- advanced settings ---
    adv = tk.LabelFrame(right, text=" 설정 ", background=BG, fg=INK,
                       bd=1, relief="groove", font=("Segoe UI", 9, "bold"))
    adv.pack(fill="x", pady=(0, 14))
    advpad = {"padx": 10}

    # pages
    ttk.Label(adv, text="페이지", style="Section.TLabel").pack(
        anchor="w", pady=(8, 2), **advpad)
    pmf = ttk.Frame(adv)
    pmf.pack(fill="x", **advpad)
    spec_entry = ttk.Entry(pmf, textvariable=page_spec_var)

    def use_custom(*_):
        # clicking / typing in the box switches to "선택" so you can type at once
        page_mode.set("custom")

    spec_entry.bind("<FocusIn>", use_custom)
    spec_entry.bind("<Button-1>", use_custom)
    spec_entry.bind("<Key>", use_custom)

    ttk.Radiobutton(pmf, text="전체", variable=page_mode, value="all").pack(
        side="left")
    ttk.Radiobutton(pmf, text="선택", variable=page_mode, value="custom").pack(
        side="left", padx=(10, 4))
    spec_entry.pack(side="left", fill="x", expand=True)
    ttk.Label(adv, text="예: 1,3,5-7", style="Muted.TLabel").pack(
        anchor="w", padx=10, pady=(2, 8))

    # text mode
    ttk.Label(adv, text="텍스트 처리", style="Section.TLabel").pack(
        anchor="w", pady=(0, 2), **advpad)
    ttk.Combobox(adv, textvariable=text_var, values=TEXT_MODES,
                state="readonly").pack(fill="x", pady=(0, 10), **advpad)

    # checkboxes
    chkrow = ttk.Frame(adv)
    chkrow.pack(anchor="w", fill="x", pady=(2, 10), **advpad)
    ttk.Checkbutton(chkrow, text="흰색 선", variable=white_var).pack(
        side="left")
    ttk.Checkbutton(chkrow, text="SAVE DXF", variable=keep_var).pack(
        side="left", padx=(20, 0))

    # save to
    ttk.Label(adv, text="저장 위치", style="Section.TLabel").pack(
        anchor="w", pady=(0, 2), **advpad)
    savef = ttk.Frame(adv)
    savef.pack(fill="x", pady=(0, 10), **advpad)
    savef.columnconfigure(0, weight=1)  # entry takes all extra width
    savef.rowconfigure(0, weight=1)  # both cells share the same row height
    ttk.Entry(savef, textvariable=out_var, style="Save.TEntry").grid(
        row=0, column=0, sticky="nsew")
    ttk.Button(savef, text="📂", width=3, style="Save.TButton",
               command=open_out_dir).grid(
        row=0, column=1, sticky="nsew", padx=(6, 0))

    # --- execution / progress (card) ---
    ttk.Label(right, text="실행", style="Section.TLabel").pack(
        anchor="w", padx=FIELD_PAD)

    STATUS_COLORS = {"idle": MUTED, "run": ACCENT,
                     "done": "#16a34a", "error": "#dc2626"}
    exec_outer = tk.Frame(right, background=BORDER)
    exec_outer.pack(fill="x", padx=FIELD_PAD, pady=(6, 0))
    exec_card = tk.Frame(exec_outer, background=PANEL)
    exec_card.pack(fill="both", padx=1, pady=1)

    strow = tk.Frame(exec_card, background=PANEL)
    strow.pack(fill="x", padx=12, pady=(11, 9))
    status_dot = tk.Label(strow, text="●", background=PANEL,
                          foreground=MUTED, font=("Segoe UI", 11))
    status_dot.pack(side="left")
    status_var = tk.StringVar(value="대기 중")
    tk.Label(strow, textvariable=status_var, background=PANEL,
             foreground=INK, font=("Segoe UI", 10, "bold")).pack(
        side="left", padx=(7, 0))

    prog = ttk.Progressbar(exec_card, mode="indeterminate",
                           style="Accent.Horizontal.TProgressbar")
    prog.pack(fill="x", padx=12, pady=(0, 13))

    def set_status(text, kind="idle"):
        status_var.set(text)
        status_dot.configure(foreground=STATUS_COLORS.get(kind, MUTED))

    def drain_log():
        try:
            while True:
                msg = log_q.get_nowait()
                log_txt.insert("end", msg + "\n")
                log_txt.see("end")
        except queue.Empty:
            pass
        root.after(120, drain_log)

    def worker(pdf_path, spec, out_dir, version, text_mode, keep, white):
        ok = True
        try:
            produced = convert(pdf_path, spec, out_dir, version, text_mode,
                               keep, log, white)
            log(f"\n✔ 완료: DWG {len(produced)}개 생성")
            log(f"  위치: {out_dir}")
            root.after(0, lambda: messagebox.showinfo(
                "완료", f"DWG {len(produced)}개 생성됨\n{out_dir}"))
        except Exception as e:
            ok = False
            log("\n✖ 오류: " + str(e))
            log(traceback.format_exc())
            root.after(0, lambda: messagebox.showerror("오류", str(e)))
        finally:
            root.after(0, lambda: finish(ok))

    def finish(ok=True):
        prog.stop()
        run_btn.configure(state="normal")
        set_status("완료" if ok else "오류", "done" if ok else "error")

    def start():
        pdf_path = pdf_var.get().strip()
        if not pdf_path or not os.path.isfile(pdf_path):
            messagebox.showwarning("확인", "PDF 또는 DXF 파일을 선택하세요.")
            return
        out_dir = out_var.get().strip() or os.path.join(
            os.path.dirname(pdf_path), "dwg")
        spec = "all" if page_mode.get() == "all" else page_spec_var.get()
        run_btn.configure(state="disabled")
        set_status("변환 중…", "run")
        prog.start(12)
        log_txt.delete("1.0", "end")
        threading.Thread(
            target=worker,
            args=(pdf_path, spec, out_dir, version_var.get(),
                  text_var.get(), keep_var.get(), white_var.get()),
            daemon=True).start()

    # --- drag & drop ---
    if _HAS_DND:
        def on_drop(event):
            paths = root.tk.splitlist(event.data)
            ok = [p for p in paths
                  if p.lower().endswith((".pdf", ".dxf"))]
            if ok:
                set_pdf(ok[0])
            elif paths:
                info_var.set("PDF 또는 DXF 파일만 끌어다 놓을 수 있어요")
                refresh_filecard()
        for w in (root, drop, listwrap, log_txt):
            w.drop_target_register(DND_FILES)
            w.dnd_bind("<<Drop>>", on_drop)

    drain_log()
    root.mainloop()


if __name__ == "__main__":
    launch_gui()
