import sys
import tkinter as tk
from tkinter import messagebox, ttk

from PIL import Image, ImageOps, ImageTk
import photo_frames as frames


class Preview(tk.Toplevel):
    def __init__(self, gallery):
        super().__init__(gallery.root, bg="#101010")
        self.gallery = gallery
        self.path = None
        self.dirty = False
        self.save_timer = None
        self.drag = None
        self.protocol("WM_DELETE_WINDOW", self.close)
        self.bind("<Escape>", lambda _: self.close())
        self.geometry(f"{min(1120,self.winfo_screenwidth()-60)}x{min(760,self.winfo_screenheight()-100)}")
        self.rowconfigure(1, weight=1)
        self.canvases = []
        for col, title in enumerate(("Source", "Framed preview")):
            self.columnconfigure(col, weight=1, uniform="panes")
            ttk.Label(self, text=title).grid(row=0, column=col, pady=8)
            canvas = tk.Canvas(self, width=220, height=200, bg="#181818", highlightthickness=0)
            canvas.grid(row=1, column=col, sticky="nsew", padx=4)
            self.canvases.append(canvas)
            canvas.bind("<Configure>", lambda _: self.draw())
            canvas.bind("<ButtonPress-1>", lambda e, c=col: self.begin(e, c))
            canvas.bind("<B1-Motion>", lambda e, c=col: self.move(e, c))
            canvas.bind("<ButtonRelease-1>", lambda _: setattr(self, "drag", None))
        bar = ttk.Frame(self, padding=8)
        bar.grid(row=2, column=0, columnspan=2, sticky="ew")
        self.choose = ttk.Button(bar, text="Select frame…", command=self.pick)
        self.choose.pack(side="left")
        self.rotation_buttons = []
        for label, direction in (("↶ 90° Left", -1), ("↷ 90° Right", 1)):
            button = ttk.Button(bar, text=label, command=lambda d=direction: self.rotate(d))
            button.pack(side="left", padx=3)
            self.rotation_buttons.append(button)
        self.zoom = tk.DoubleVar(value=1)
        self.slider = ttk.Scale(bar, from_=1, to=5, variable=self.zoom, command=self.zoom_changed)
        self.slider.pack(side="left", padx=10)
        self.caption = ttk.Label(bar)
        self.caption.pack(side="left")
        self.reset = ttk.Button(bar, text="Center & reset", command=lambda: self.adjust(frames.DEFAULT))
        self.reset.pack(side="right", padx=6)

        if sys.platform == "darwin":
            from AppKit import NSEvent, NSEventMaskMagnify
            self.pinch_factor = 1.0
            self.pinch_timer = self.after(20, self.drain_pinch)
            monitor = NSEvent.addLocalMonitorForEventsMatchingMask_handler_(NSEventMaskMagnify, self.pinch_event)

            def remove_monitor(event):
                if event.widget is self:
                    NSEvent.removeMonitor_(monitor)
                    self.after_cancel(self.pinch_timer)
            self.bind("<Destroy>", remove_monitor)

    def pinch_event(self, event):
        # AppKit invokes this inside Tcl's native event dispatch. Never enter Tk here.
        self.pinch_factor *= max(0.01, 1 + event.magnification())
        return event

    def drain_pinch(self):
        factor = self.pinch_factor
        self.pinch_factor = 1.0
        self.pinch_timer = self.after(20, self.drain_pinch)
        if factor == 1.0:
            return
        if not self.path or not self.key:
            return
        x, y = self.winfo_pointerxy()
        widget = self.winfo_containing(x, y)
        if widget not in self.canvases or self.grab_current() is not None:
            return
        col = self.canvases.index(widget)
        bx, by, w, h = self.bounds[col]
        px = x - widget.winfo_rootx() - bx
        py = y - widget.winfo_rooty() - by
        if not (0 <= px <= w and 0 <= py <= h):
            return
        self.pinch(factor - 1, col, px / w, py / h)
        return None

    def pinch(self, delta, col, x, y):
        zoom, cx, cy = self.position
        target = min(5.0, max(1.0, zoom * (1 + delta)))
        if target == zoom:
            return
        left, top, right, bottom = frames.crop_box(self.original_size, self.position)
        width, height = self.original_size
        if col:
            x = (left + x * (right - left)) / width
            y = (top + y * (bottom - top)) / height
        ratio = zoom / target
        self.adjust((target, x + (cx-x)*ratio, y + (cy-y)*ratio))

    def rotate(self, direction):
        zoom, cx, cy = self.position
        self.turns = (self.turns + direction) % 4
        self.source = frames.rotate_photo(self.source, direction)
        self.original_size = self.original_size[::-1]
        self.drag = None
        self.adjust((zoom, 1-cy, cx) if direction == 1 else (zoom, cy, 1-cx))

    def settle(self):
        return not self.dirty or self.save()

    def close(self):
        if self.settle():
            self.destroy()

    def pick(self):
        if self.path:
            self.gallery.frame_picker(self.path)

    def load(self, path):
        self.path = path
        self.drag = None
        output = frames.rendered(path)
        self.key = output.stem if output != path else None
        self.position, self.turns = frames.placement(output) if self.key else (frames.DEFAULT, int(frames.portrait_path(path).is_file()))
        self.zoom.set(self.position[0])
        with Image.open(path) as image:
            source = ImageOps.exif_transpose(image).convert("RGB")
        source = frames.rotate_photo(source, self.turns)
        self.original_size = source.size
        source.thumbnail((2000, 2000))
        self.source = source
        if self.key:
            with Image.open(frames.ART / (self.key + ".jpeg")) as art:
                self.art = art.convert("RGB")
        self.dirty = False
        self.title(path.name.partition("_")[2])
        self.draw()

    def zoom_changed(self, value):
        if self.path and self.key:
            self.adjust((float(value), *self.position[1:]))

    def adjust(self, position):
        box = frames.crop_box(self.original_size, position)
        w, h = self.original_size
        self.position = (position[0], (box[0]+box[2])/(2*w), (box[1]+box[3])/(2*h))
        self.zoom.set(position[0])
        self.dirty = True
        if self.save_timer is not None:
            self.after_cancel(self.save_timer)
        self.save_timer = self.after(500, self.save)
        self.draw()

    def draw(self):
        if not self.path:
            return
        self.icons = []
        self.bounds = []
        for col, canvas in enumerate(self.canvases):
            canvas.delete("all")
            cw, ch = canvas.winfo_width(), canvas.winfo_height()
            if col and not self.key:
                canvas.create_text(cw/2, ch/2, text="Choose a frame to position this photo", fill="#cccccc")
                continue
            image = self.art if col else self.source
            scale = min(cw/image.width, ch/image.height)
            w, h = max(1, round(image.width*scale)), max(1, round(image.height*scale))
            x, y = (cw-w)/2, (ch-h)/2
            view = image.resize((w,h), Image.Resampling.BILINEAR)
            box = frames.crop_box(self.source.size, self.position)
            if col:
                ox, oy = frames.origin(self.key)
                fx, fy = w/image.width, h/image.height
                left, top = round(ox*fx), round(oy*fy)
                ow = max(1, round((ox+frames.OPENING[0])*fx)-left)
                oh = max(1, round((oy+frames.OPENING[1])*fy)-top)
                composed = image.copy()
                composed.paste(self.source.resize(frames.OPENING, Image.Resampling.BILINEAR, box=box), (ox, oy))
                view = composed.resize((w,h), Image.Resampling.BILINEAR)
                self.bounds.append((x+left,y+top,ow,oh))
            else:
                self.bounds.append((x,y,w,h))
            icon = ImageTk.PhotoImage(view)
            self.icons.append(icon)
            canvas.create_image(x,y,image=icon,anchor="nw")
            if not col and self.key:
                # Project the final print crop onto the oriented source image.
                l,t,r,b = frames.crop_box(self.original_size, self.position)
                sw,sh = self.original_size
                canvas.create_rectangle(x+l*w/sw,y+t*h/sh,x+r*w/sw,y+b*h/sh,outline="#55e4cb",width=3)
        self.slider.configure(state="normal" if self.key else "disabled")
        for button in self.rotation_buttons:
            button.configure(state="normal" if self.key else "disabled")
        self.reset.configure(state="normal" if self.key else "disabled")
        self.caption.configure(text=f"Zoom {self.position[0]:.1f}×" if self.key else "")

    def begin(self, event, col):
        self.drag = None
        if not self.key:
            return
        x,y,w,h = self.bounds[col]
        if x <= event.x <= x+w and y <= event.y <= y+h:
            self.drag = (event.x,event.y,self.position)

    def move(self, event, col):
        if not self.drag:
            return
        x,y,start = self.drag
        _,_,w,h = self.bounds[col]
        dx,dy = (event.x-x)/w,(event.y-y)/h
        if col:
            l,t,r,b = frames.crop_box(self.original_size,start)
            dx *= -(r-l)/self.original_size[0]
            dy *= -(b-t)/self.original_size[1]
        self.adjust((start[0],start[1]+dx,start[2]+dy))

    def save(self):
        if self.save_timer is not None:
            self.after_cancel(self.save_timer)
            self.save_timer = None
        try:
            frames.apply(self.path,self.key,self.position,self.turns)
        except (ValueError,OSError) as exc:
            messagebox.showerror("Could not save crop",str(exc),parent=self)
            return False
        self.gallery.add(self.path)
        self.dirty = False
        self.draw()
        return True
