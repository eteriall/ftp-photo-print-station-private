import os
import queue
import re
import secrets
import shutil
import subprocess
import tempfile
import threading
import tkinter as tk
import uuid
from pathlib import Path
from tkinter import messagebox, ttk
from urllib.parse import unquote, urlsplit

from PIL import Image, ImageOps, ImageTk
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
    auth.add_user("camera", password, str(staging), perm="elwm")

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
            if self.folder:
                shutil.rmtree(self.folder, ignore_errors=True)

        def on_file_received(self, filename):
            path = Path(filename)
            try:
                with Image.open(path) as photo:
                    if photo.format != "JPEG":
                        raise ValueError("Choose JPEG only on the camera.")
                    photo.verify()
                dest = PHOTOS / (uuid.uuid4().hex + "_" + path.stem + ".jpg")
                path.replace(dest)
                events.put(("photo", dest))
            except (OSError, ValueError, Image.DecompressionBombError) as exc:
                events.put(("notice", f"Skipped {path.name}: {exc}"))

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
        if parsed.scheme == "dnssd":
            service = unquote(parsed.netloc).split("._ipp")[0]
            probe = run("ippfind", "-T", "2", "_ipp._tcp", "_ipps._tcp",
                        "--name", "^" + re.escape(service) + "$", "--ls")
            online = probe.returncode == 0 and bool(probe.stdout.strip())
        elif parsed.scheme in ("ipp", "ipps"):
            probe = run("ipptool", "-T", "3", uri,
                        "/usr/share/cups/ipptool/get-printer-attributes.test")
            online = probe.returncode == 0
        else:
            online = False
        printers[name] = ("Online" if online else "Connection unverified", True)
    return printers


class Gallery:
    def __init__(self, root):
        self.root = root
        self.events = queue.Queue()
        self.peers = []
        self.thumbs = {}
        self.printers = {}
        self.server = None
        self.printing = False
        root.title("SELPHY Gallery")
        root.geometry("840x650")
        panel = ttk.Frame(root, padding=16)
        panel.pack(fill="both", expand=True)
        self.camera = tk.StringVar(value="Camera · Waiting for FTP login")
        self.network = tk.StringVar()
        self.status = tk.StringVar(value="Checking printer…")
        self.notice = tk.StringVar(value="Select photos to print. Use ⌘-click or Shift-click for multiple photos.")
        for var in (self.camera, self.network, self.status):
            ttk.Label(panel, textvariable=var).pack(anchor="w", pady=2)
        self.target = ttk.Combobox(panel, state="readonly")
        self.target.pack(anchor="w")
        self.target.bind("<<ComboboxSelected>>", self.controls)
        style = ttk.Style()
        style.configure("Photos.Treeview", rowheight=84)
        body = ttk.Frame(panel)
        body.pack(fill="both", expand=True, pady=10)
        self.photos = ttk.Treeview(body, style="Photos.Treeview", show="tree", selectmode="extended")
        bar = ttk.Scrollbar(body, command=self.photos.yview)
        self.photos.configure(yscrollcommand=bar.set)
        bar.pack(side="right", fill="y")
        self.photos.pack(fill="both", expand=True)
        self.photos.bind("<<TreeviewSelect>>", self.controls)
        self.button = ttk.Button(panel, command=self.print_selected)
        self.button.pack(anchor="e")
        ttk.Label(panel, textvariable=self.notice, wraplength=780).pack(anchor="w")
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
            self.network.set(f"Camera FTP setup · {host}   Port {PORT}   User camera   Password {password}   Passive mode")
        except (OSError, RuntimeError) as exc:
            self.camera.set(f"Camera receiver unavailable · {exc}")
        self.controls()
        self.poll()
        self.check_printer()

    def add(self, path):
        try:
            with Image.open(path) as photo:
                photo.draft("RGB", (240, 240))
                thumb = ImageOps.exif_transpose(photo)
                thumb.thumbnail((116, 78))
                self.thumbs[path] = ImageTk.PhotoImage(thumb)
            self.photos.insert("", 0, iid=str(path), text="   " + path.name.partition("_")[2],
                               image=self.thumbs[path])
        except (OSError, ValueError, Image.DecompressionBombError) as exc:
            self.notice.set(f"Could not display {path.name}: {exc}")

    def check_printer(self):
        def check():
            try:
                self.events.put(("printers", printer_status()))
            except (OSError, subprocess.SubprocessError) as exc:
                self.events.put(("printer_error", str(exc)))
        threading.Thread(target=check, daemon=True).start()

    def controls(self, event=None):
        name = self.target.get()
        count = len(self.photos.selection())
        state, usable = self.printers.get(name, ("No SELPHY queue configured on this Mac", False))
        self.status.set("Printer · " + state)
        self.button.configure(text=f"Print selected ({count})",
                              state="normal" if count and usable and not self.printing else "disabled")

    def print_selected(self):
        name = self.target.get()
        paths = self.photos.selection()
        if self.printing or not paths or not self.printers.get(name, ("", False))[1]:
            return
        if not messagebox.askokcancel("Print photos", f"Send {len(paths)} selected photo(s) to {name}?"):
            return
        self.printing = True
        self.controls()

        def submit():
            sent = 0
            try:
                for path in paths:
                    result = run("lp", "-d", name, path)
                    if result.returncode:
                        raise RuntimeError(result.stderr.strip())
                    sent += 1
                msg = f"Submitted {sent} photo(s) to {name}."
            except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
                msg = f"Confirmed {sent} submission(s) before error: {exc}. Check the print queue before retrying."
            self.events.put(("printed", msg))
        threading.Thread(target=submit, daemon=True).start()

    def poll(self):
        while not self.events.empty():
            kind, value = self.events.get_nowait()
            if kind in ("login", "logout"):
                if kind == "login":
                    self.peers.append(value)
                elif value in self.peers:
                    self.peers.remove(value)
                self.camera.set("Camera · " + ("FTP connected from " + self.peers[0] if self.peers else "Waiting for FTP login"))
            elif kind == "photo":
                self.add(value)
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
                    self.printing = False
                    self.controls()
                self.notice.set(value)
        self.root.after(150, self.poll)


if __name__ == "__main__":
    root = tk.Tk()
    gallery = Gallery(root)
    root.mainloop()
