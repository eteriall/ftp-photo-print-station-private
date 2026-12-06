from preview_editor import Preview
import photo_frames
import math
import os
import queue
import re
import secrets
import shutil
from concurrent.futures import ThreadPoolExecutor
import socket
import subprocess
import tempfile
import threading
import tkinter as tk
import uuid
from pathlib import Path
from tkinter import messagebox, ttk
from urllib.parse import unquote, urlsplit

from PIL import Image, ImageDraw, ImageFilter, ImageOps, ImageTk
from pyftpdlib.authorizers import DummyAuthorizer
from pyftpdlib.handlers import FTPHandler
from pyftpdlib.servers import FTPServer

DATA = Path.home() / "Library/Application Support/SELPHY Gallery"
PHOTOS = DATA / "Photos"
PORT = 2121


def run(*args, timeout=8):
    return subprocess.run(args, capture_output=True, text=True, timeout=timeout,
                          env={**os.environ, "LC_ALL": "C"})


def wifi_address():
    route = run("/sbin/route", "-n", "get", "default")
    interface = re.search(r"interface: (\S+)", route.stdout)
    for name in dict.fromkeys([interface[1] if interface else "en0", "en0", "en1"]):
        address = run("/usr/sbin/ipconfig", "getifaddr", name).stdout.strip()
        if address:
            return address
    raise RuntimeError("Connect the Mac to Wi-Fi and reopen the gallery.")


def start_receiver(host, password, events):
    staging = DATA / "Incoming"
    staging.mkdir(exist_ok=True)
    auth = DummyAuthorizer()
    auth.add_user("camera", password, str(staging), perm="elwmf")

    class Receiver(FTPHandler):
        authorizer = auth
        passive_ports = range(50000, 50010)
        authenticated_peer = None
        folder = None

        def on_login(self, username):
            self.folder = tempfile.mkdtemp(dir=staging)
            self.fs.root = self.folder
            self.authenticated_peer = self.remote_ip
            events.put(("login", self.remote_ip))

        def on_disconnect(self):
            if self.authenticated_peer:
                events.put(("logout", self.authenticated_peer))

        def ftp_STOR(self, file, mode="w"):
            result = super().ftp_STOR(file, mode)
            if result is not None:
                events.put(("receiving", Path(file)))
            return result

        def on_incomplete_file_received(self, filename):
            events.put(("end_receive", Path(filename)))
            events.put(("notice", f"Transfer interrupted: {Path(filename).name}"))

        def on_file_received(self, filename):
            try:
                self.import_photo(filename, interrupted=False)
            finally:
                events.put(("end_receive", Path(filename)))

        def import_photo(self, filename, interrupted):
            path = Path(filename)
            try:
                with Image.open(path) as photo:
                    if photo.format not in ("JPEG", "MPO"):
                        raise ValueError(f"Unsupported image format: {photo.format}")
                    photo.load()
                dest = PHOTOS / (uuid.uuid4().hex + "_" + path.stem + ".jpg")
                # Keep the uploaded filename available for camera FTP commands.
                shutil.copyfile(path, dest)
                events.put(("photo", dest))
            except (OSError, ValueError, Image.DecompressionBombError) as exc:
                reason = "Transfer interrupted" if interrupted else "Cannot read photo"
                events.put(("notice", f"{reason}: {path.name} ({path.stat().st_size:,} bytes retained). {exc}"))

    server = FTPServer((host, PORT), Receiver)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def printer_status():
    devices = run("lpstat", "-v")
    printers = {}
    for line in devices.stdout.splitlines():
        match = re.match(r"device for (\S+): (.+)", line)
        if not match:
            continue
        name, uri = match.groups()
        if "selphy" not in unquote(name + uri).lower():
            continue
        state = run("lpstat", "-p", name).stdout.strip()
        if "disabled" in state or "not accepting" in run("lpstat", "-a", name).stdout:
            printers[name] = "Queue paused or rejecting jobs", False
            continue
        parsed = urlsplit(uri)
        try:
            if parsed.scheme == "dnssd":
                service = unquote(parsed.netloc).rstrip(".") + "."
                probe = run("ippfind", "-T", "2", service, "--print")
                online = False
                if probe.stdout.strip():
                    endpoint = urlsplit(probe.stdout.splitlines()[0])
                    with socket.create_connection((endpoint.hostname, endpoint.port or 631), timeout=2):
                        online = True
            elif parsed.scheme in ("ipp", "ipps"):
                probe = run("ipptool", "-T", "3", uri,
                            "/usr/share/cups/ipptool/get-printer-attributes.test")
                online = probe.returncode == 0
            else:
                online = False
        except (OSError, subprocess.TimeoutExpired):
            online = False
        printers[name] = ("Online" if online else "Connection unverified", True)
    return printers


def spinner_frames():
    backdrop = Image.new("RGB", (116, 78), "#212326")
    brush = ImageDraw.Draw(backdrop)
    brush.ellipse((-18, 30, 86, 90), fill="#494c51")
    brush.ellipse((66, -22, 126, 48), fill="#36393d")
    backdrop = backdrop.filter(ImageFilter.GaussianBlur(12))
    frames = []
    for phase in range(12):
        frame = backdrop.copy()
        brush = ImageDraw.Draw(frame)
        for i in range(12):
            angle = i * math.tau / 12
            x, y = 58 + 11 * math.cos(angle), 39 + 11 * math.sin(angle)
            shade = 75 + ((i - phase) % 12) * 16
            brush.ellipse((x-2, y-2, x+2, y+2), fill=(shade,) * 3)
        frames.append(ImageTk.PhotoImage(frame))
    return frames


def query_job(job_id):
    result = run("ipptool", "-tv", f"ipp://localhost/jobs/{job_id}",
                 "/usr/share/cups/ipptool/get-job-attributes.test", timeout=3)
    state = re.search(r"job-state \(enum\) = ([\w-]+)", result.stdout)
    if state:
        return state[1]
    if "client-error-not-found" in result.stdout:
        return "expired"
    return "unknown"


JOB_LABELS = {"pending": "Queued", "pending-held": "Held", "processing": "Printing",
              "processing-stopped": "Stopped", "canceled": "Canceled", "aborted": "Failed",
              "completed": "Completed", "expired": "History expired", "unknown": "Checking job"}


class Gallery:
    def __init__(self, root):
        self.root = root
        self.editor = None
        root.protocol("WM_DELETE_WINDOW", self.close)
        self.events = queue.Queue()
        self.peers = []
        self.thumbs = {}
        self.printers = {}
        self.server = None
        self.receiving = set()
        self.jobs = {}
        self.job_probe = False
        self.tick = 0
        self.frames = spinner_frames()
        self.pending = 0
        self.spool = ThreadPoolExecutor(max_workers=1)
        self.auto = False
        root.title("SELPHY Gallery")
        root.geometry("1000x720")
        root.minsize(800, 570)
        bg, card, ink, muted = "#090909", "#181818", "#ffffff", "#bababa"
        style = ttk.Style(root)
        style.theme_use("clam")
        style.configure(".", background=bg, foreground=ink, font=("Helvetica Neue", 13))
        style.configure("Photos.Treeview", background=card, fieldbackground=card,
                        foreground=ink, borderwidth=0, rowheight=88)
        style.map("Photos.Treeview", background=[("selected", "#393939")])
        style.configure("TCombobox", arrowcolor=ink, bordercolor="#424242")
        style.map("TCombobox", fieldbackground=[("readonly", card)], foreground=[("readonly", ink)])
        style.configure("TButton", background="#fafafa", foreground="#171717", padding=(14, 8))
        style.map("TButton", background=[("disabled", "#272727"), ("active", "#dedede")],
                  foreground=[("disabled", "#999999")])
        root.configure(bg=bg)
        panel = tk.Frame(root, bg=bg, padx=22, pady=18)
        panel.pack(fill="both", expand=True)
        header = tk.Frame(panel, bg=bg)
        header.pack(fill="x")
        tk.Label(header, text="SELPHY Gallery", font=("Helvetica Neue", 28, "bold"),
                 bg=bg, fg=ink).pack(side="left")
        self.logos = []
        for logo in ("cob", "amd"):
            with Image.open(Path(__file__).parent / "assets" / (logo + ".png")) as artwork:
                artwork.thumbnail((134, 27), Image.Resampling.LANCZOS)
                icon = ImageTk.PhotoImage(artwork)
            self.logos.append(icon)
            tk.Label(header, image=icon, bg=bg).pack(side="right", padx=(14, 0))

        devices = tk.Frame(panel, bg=bg)
        devices.pack(fill="x", pady=(18, 8))
        self.camera = tk.StringVar(value="Waiting for camera login")
        self.network = tk.StringVar()
        self.status = tk.StringVar(value="Checking connection…")
        self.notice = tk.StringVar(value="Select photos to print.")
        for column, (title, var) in enumerate((("CAMERA", self.camera), ("PRINTER", self.status))):
            devices.columnconfigure(column, weight=1, uniform="device")
            box = tk.Frame(devices, bg=card, padx=14, pady=9)
            box.grid(row=0, column=column, sticky="nsew", padx=(0, 4) if not column else (4, 0))
            tk.Label(box, text=title, bg=card, fg=muted, font=("Helvetica Neue", 10, "bold")).pack(anchor="w")
            tk.Label(box, textvariable=var, bg=card, fg=ink, font=("Helvetica Neue", 15, "bold")).pack(anchor="w")
            if column:
                self.target = ttk.Combobox(box, state="readonly")
                self.target.pack(anchor="w", pady=3)
                self.target.bind("<<ComboboxSelected>>", self.controls)
            else:
                tk.Label(box, textvariable=self.network, bg=card, fg=muted, justify="left",
                         font=("Helvetica Neue", 11)).pack(anchor="w")
        toolbar = tk.Frame(panel, bg=bg)
        toolbar.pack(fill="x", pady=6)
        tk.Label(toolbar, text="Photos", bg=bg, fg=ink, font=("Helvetica Neue", 20, "bold")).pack(side="left")
        self.switch = tk.Canvas(toolbar, width=52, height=28, bg=bg, highlightthickness=0,
                                takefocus=True, cursor="hand2")
        self.switch.pack(side="right")
        self.switch.bind("<Button-1>", self.toggle_auto)
        self.switch.bind("<space>", self.toggle_auto)
        self.switch.bind("<Return>", self.toggle_auto)
        self.switch_label = tk.Label(toolbar, bg=bg, fg=ink, cursor="hand2")
        self.switch_label.pack(side="right", padx=8)
        self.switch_label.bind("<Button-1>", self.toggle_auto)
        self.draw_switch()
        self.auto_rotate = True
        self.rotate_switch = tk.Canvas(toolbar, width=52, height=28, bg=bg, highlightthickness=0,
                                       takefocus=True, cursor="hand2")
        self.rotate_switch.pack(side="right", padx=(0, 14))
        self.rotate_label = tk.Label(toolbar, bg=bg, fg=ink, cursor="hand2")
        self.rotate_label.pack(side="right", padx=6)
        for binding in ("<Button-1>", "<space>", "<Return>"):
            self.rotate_switch.bind(binding, self.toggle_rotate)
        self.rotate_label.bind("<Button-1>", self.toggle_rotate)
        self.draw_rotate_switch()
        self.auto_frame = True
        self.default_frame = next(iter(photo_frames.LABELS))
        self.frame_switch = tk.Canvas(toolbar, width=52, height=28, bg=bg, highlightthickness=0,
                                      takefocus=True, cursor="hand2")
        self.frame_switch.pack(side="right", padx=(0, 20))
        self.frame_label = tk.Label(toolbar, bg=bg, fg=ink, cursor="hand2")
        self.frame_label.pack(side="right", padx=8)
        for binding in ("<Button-1>", "<space>", "<Return>"):
            self.frame_switch.bind(binding, self.toggle_frame)
        self.frame_label.bind("<Button-1>", self.toggle_frame)
        self.frame_bar = tk.Frame(panel, bg=bg)
        self.frame_bar.pack(fill="x")
        self.frame_choice = ttk.Button(self.frame_bar, command=lambda: self.frame_picker())
        self.draw_frame_switch()
        footer = tk.Frame(panel, bg=bg)
        footer.pack(side="bottom", fill="x", pady=(10, 0))
        self.button = ttk.Button(footer, command=self.print_selected)
        self.button.pack(side="right")
        tk.Label(footer, textvariable=self.notice, bg=bg, fg=muted, wraplength=560,
                 justify="left").pack(side="left")
        body = tk.Frame(panel, bg=card)
        body.pack(fill="both", expand=True)
        self.photos = ttk.Treeview(body, height=4, style="Photos.Treeview", show="tree", selectmode="extended")
        self.photos.configure(columns=("activity", "actions"))
        self.photos.column("activity", width=140, stretch=False, anchor="center")
        self.photos.column("actions", width=48, stretch=False, anchor="center")
        self.photos.bind("<Button-1>", self.row_click)
        self.photos.tag_configure("receiving", background="#202124", foreground="#b7bac0")
        bar = ttk.Scrollbar(body, command=self.photos.yview)
        self.photos.configure(yscrollcommand=bar.set)
        bar.pack(side="right", fill="y")
        self.photos.pack(fill="both", expand=True)
        self.photos.bind("<<TreeviewSelect>>", self.controls)
        PHOTOS.mkdir(parents=True, exist_ok=True)
        for path in sorted(PHOTOS.glob("*.jpg"), key=lambda p: p.stat().st_mtime):
            self.add(path)
        try:
            host = wifi_address()
            secret = DATA / "ftp-password"
            if not secret.exists():
                with open(secret, "x", opener=lambda p, f: os.open(p, f, 0o600)) as f:
                    f.write(secrets.token_hex(5))
            password = secret.read_text().strip()
            self.server = start_receiver(host, password, self.events)
            self.network.set(f"FTP  {host}:{PORT}  ·  Passive\nUser  camera     Password  {password}")
        except (OSError, RuntimeError) as exc:
            self.camera.set(f"Camera receiver unavailable · {exc}")
        self.controls()
        self.poll()
        self.check_printer()

    def close(self):
        if not self.editor or not self.editor.winfo_exists() or self.editor.settle():
            self.root.destroy()

    def add(self, path):
        try:
            output = photo_frames.rendered(path)
            with Image.open(photo_frames.print_image(path)) as photo:
                photo.draft("RGB", (240, 240))
                thumb = ImageOps.exif_transpose(photo)
                thumb.thumbnail((116, 78))
                self.thumbs[path] = ImageTk.PhotoImage(thumb)
            title = "   " + path.name.partition("_")[2]
            if output != path:
                title += "   ·   " + photo_frames.LABELS[output.stem]
            if self.photos.exists(str(path)):
                self.photos.item(str(path), text=title, image=self.thumbs[path])
            else:
                self.photos.insert("", 0, iid=str(path), text=title, image=self.thumbs[path],
                                   values=("", "•••"))
        except (OSError, ValueError, Image.DecompressionBombError) as exc:
            self.notice.set(f"Could not display {path.name}: {exc}")

    def check_printer(self):
        def check():
            try:
                self.events.put(("printers", printer_status()))
            except (OSError, subprocess.SubprocessError) as exc:
                self.events.put(("printer_error", str(exc)))
        threading.Thread(target=check, daemon=True).start()

    def draw_switch(self):
        self.paint_switch(self.switch, self.auto)
        self.switch_label.configure(text="Auto-print  " + ("On" if self.auto else "Off"))

    @staticmethod
    def paint_switch(canvas, enabled):
        canvas.delete("all")
        color = "#40a96a" if enabled else "#535353"
        canvas.create_oval(2, 2, 26, 26, fill=color, outline="")
        canvas.create_oval(25, 2, 49, 26, fill=color, outline="")
        canvas.create_rectangle(14, 2, 37, 26, fill=color, outline="")
        left = 27 if enabled else 5
        canvas.create_oval(left, 5, left+18, 23, fill="white", outline="")

    def draw_rotate_switch(self):
        self.paint_switch(self.rotate_switch, self.auto_rotate)
        self.rotate_label.configure(text="Auto-rotate to vertical  " + ("On" if self.auto_rotate else "Off"))

    def toggle_rotate(self, event=None):
        self.auto_rotate = not self.auto_rotate
        self.draw_rotate_switch()

    def draw_frame_switch(self):
        self.paint_switch(self.frame_switch, self.auto_frame)
        self.frame_label.configure(text="Auto-apply frame  " + ("On" if self.auto_frame else "Off"))
        self.frame_choice.configure(text=photo_frames.LABELS[self.default_frame] + "  ▾")
        if self.auto_frame:
            self.frame_choice.pack(anchor="e", pady=(0, 6))
        else:
            self.frame_choice.pack_forget()

    def toggle_frame(self, event=None):
        self.auto_frame = not self.auto_frame
        self.draw_frame_switch()

    def row_click(self, event):
        row = self.photos.identify_row(event.y)
        path = Path(row)
        if path not in self.thumbs:
            return
        if self.photos.identify_column(event.x) == "#2":
            menu = tk.Menu(self.root, tearoff=False)
            menu.add_command(label="Select frame…", command=lambda: self.frame_picker(path))
            usable = self.printers.get(self.target.get(), ("", False))[1]
            menu.add_command(label="Reprint", state="normal" if usable else "disabled",
                             command=lambda: self.submit_print(self.target.get(), (row,)))
            menu.tk_popup(event.x_root, event.y_root)
            return "break"
        if "image" in self.photos.identify_element(event.x, event.y).lower():
            self.preview(path)
            return "break"

    def frame_picker(self, path=None):
        popup = tk.Toplevel(self.root, bg="#181818")
        popup.title("Select frame" if path else "Default frame")
        popup.transient(self.root)
        popup.grab_set()
        popup.icons = []
        current = photo_frames.rendered(path).stem if path else self.default_frame

        def choose(key):
            if path:
                editing = self.editor and self.editor.winfo_exists() and self.editor.path == path
                if editing and not self.editor.settle():
                    return
                try:
                    photo_frames.apply(path, key)
                except (OSError, ValueError) as exc:
                    messagebox.showerror("Frame unavailable", str(exc), parent=popup)
                    return
                self.add(path)
                if editing:
                    self.editor.load(path)
            else:
                self.default_frame = key
                self.draw_frame_switch()
            popup.destroy()

        for index, (key, label) in enumerate(photo_frames.LABELS.items()):
            with Image.open(photo_frames.ART / (key + ".jpeg")) as art:
                art.thumbnail((100, 144), Image.Resampling.LANCZOS)
                icon = ImageTk.PhotoImage(art)
            popup.icons.append(icon)
            ttk.Button(popup, text=("✓ " if current == key else "") + label, image=icon,
                       compound="top", command=lambda k=key: choose(k)).grid(
                           row=index//3, column=index%3, padx=4, pady=4, sticky="nsew")
        if path:
            ttk.Button(popup, text="Use source without frame", command=lambda: choose(None)).grid(
                row=2, column=0, columnspan=3, pady=6)

    def preview(self, path):
        if self.editor is None or not self.editor.winfo_exists():
            self.editor = Preview(self)
        if self.editor.path != path and self.editor.settle():
            self.editor.load(path)
        self.editor.deiconify()
        self.editor.lift()
        self.editor.focus_set()

    def toggle_auto(self, event=None):
        if not self.auto and not self.printers.get(self.target.get(), ("", False))[1]:
            self.notice.set("Select an accepting SELPHY printer to enable auto-print.")
            return
        self.auto = not self.auto
        self.draw_switch()
        self.notice.set("New photos will print as they arrive." if self.auto else "Manual printing enabled.")

    def selected_photos(self):
        return tuple(path for path in self.photos.selection() if Path(path) in self.thumbs)

    def controls(self, event=None):
        name = self.target.get()
        count = len(self.selected_photos())
        state, usable = self.printers.get(name, ("No SELPHY queue configured on this Mac", False))
        self.status.set(state)
        self.button.configure(text=f"Print selected ({count})",
                              state="normal" if count and usable and not self.pending else "disabled")

    def print_selected(self):
        name = self.target.get()
        paths = self.selected_photos()
        if self.pending or not paths or not self.printers.get(name, ("", False))[1]:
            return
        if not messagebox.askokcancel("Print photos", f"Send {len(paths)} selected photo(s) to {name}?"):
            return
        self.submit_print(name, paths)

    def submit_print(self, name, paths):
        if self.editor and self.editor.winfo_exists() and str(self.editor.path) in paths:
            if not self.editor.settle():
                return
        outputs = [(path, photo_frames.print_image(Path(path))) for path in paths]
        self.pending += 1
        self.controls()

        def submit():
            sent = 0
            try:
                for path, output in outputs:
                    result = run("lp", "-d", name, str(output))
                    if result.returncode:
                        raise RuntimeError(result.stderr.strip())
                    sent += 1
                    match = re.search(r"request id is .+-(\d+)\b", result.stdout)
                    self.events.put(("job", (str(path), int(match[1]) if match else None)))
                msg = f"Submitted {sent} photo(s) to {name}."
            except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
                msg = f"Confirmed {sent} submission(s) before error: {exc}. Check the print queue before retrying."
            self.events.put(("printed", msg))
        self.spool.submit(submit)

    def refresh_jobs(self):
        ids = tuple(self.jobs)
        self.job_probe = True

        def check():
            states = {}
            for job in ids:
                try:
                    states[job] = query_job(job)
                except (OSError, subprocess.SubprocessError):
                    states[job] = "unknown"
            self.events.put(("job_states", states))
        threading.Thread(target=check, daemon=True).start()

    def poll(self):
        while not self.events.empty():
            kind, value = self.events.get_nowait()
            if kind in ("login", "logout"):
                if kind == "login":
                    self.peers.append(value)
                elif value in self.peers:
                    self.peers.remove(value)
                self.camera.set("Connected · " + self.peers[0] if self.peers else "Disconnected · waiting for login")
            elif kind == "receiving":
                row = str(value)
                if row not in self.receiving:
                    self.photos.insert("", 0, iid=row, text="   " + value.name, tags=("receiving",),
                                       values=("Receiving…",), image=self.frames[0])
                    self.receiving.add(row)
            elif kind == "end_receive":
                row = str(value)
                self.receiving.discard(row)
                if self.photos.exists(row):
                    self.photos.delete(row)
            elif kind == "job":
                row, job = value
                if job:
                    self.jobs[job] = row
                self.photos.set(row, "activity", "Queued" if job else "Submitted")
            elif kind == "job_states":
                self.job_probe = False
                # A photo can be printed twice. Prefer its active job over a finished one.
                priority = {}
                for job, state in value.items():
                    row = self.jobs[job]
                    terminal = state in ("completed", "aborted", "canceled", "expired")
                    rank = 0 if terminal else 2 if state == "processing" else 1
                    if rank >= priority.get(row, -1):
                        self.photos.set(row, "activity", JOB_LABELS.get(state, state))
                        priority[row] = rank
                    if terminal:
                        del self.jobs[job]
            elif kind == "photo":
                self.notice.set(f"Received {value.name.partition('_')[2]}")
                try:
                    if self.auto_rotate:
                        photo_frames.prepare_portrait(value)
                    if self.auto_frame:
                        photo_frames.apply(value, self.default_frame)
                except (OSError, ValueError) as exc:
                    self.add(value)
                    self.notice.set(f"Saved source. Photo processing failed: {exc}")
                    continue
                self.add(value)
                if self.auto:
                    name = self.target.get()
                    if self.printers.get(name, ("", False))[1]:
                        self.submit_print(name, (str(value),))
                    else:
                        self.notice.set(f"Saved {value.name.partition('_')[2]}. Printer unavailable; print manually.")
            elif kind in ("printers", "printer_error"):
                self.printers = value if kind == "printers" else {}
                self.target["values"] = tuple(self.printers)
                if self.target.get() not in self.printers:
                    self.target.set(next(iter(self.printers), ""))
                self.controls()
                if kind == "printer_error":
                    self.status.set("Printer check failed · " + value)
                self.root.after(5000, self.check_printer)
            else:
                if kind == "printed":
                    self.pending -= 1
                    self.controls()
                self.notice.set(value)
        for row in self.receiving:
            self.photos.item(row, image=self.frames[self.tick % len(self.frames)])
        if self.jobs and not self.job_probe and self.tick % 8 == 0:
            self.refresh_jobs()
        self.tick += 1
        self.root.after(125, self.poll)


if __name__ == "__main__":
    root = tk.Tk()
    gallery = Gallery(root)
    root.mainloop()
