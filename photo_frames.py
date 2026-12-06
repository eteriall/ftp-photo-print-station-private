import json
import os
import uuid
import tempfile
from pathlib import Path

from PIL import Image, ImageOps

ART = Path(__file__).parent / "assets" / "frames"
LABELS = {
    "local-hack-cyan": "Local Hack · Cyan",
    "local-hack-partners-above": "Local Hack · Logos above",
    "local-hack-partners-below": "Local Hack · Logos below",
    "first-place": "1st place",
    "second-place": "2nd place",
    "third-place": "3rd place",
}


def folder(source):
    return source.parent.parent / "Framed" / source.stem


def portrait_path(source):
    return source.parent.parent / "Portrait" / source.name


def prepare_portrait(source):
    with Image.open(source) as photo:
        upright = ImageOps.exif_transpose(photo)
        if upright.width <= upright.height:
            return
        target = portrait_path(source)
        target.parent.mkdir(exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as tmp:
            try:
                rotate_photo(upright, 1).convert("RGB").save(tmp, "JPEG", quality=96, subsampling=0)
                tmp.flush()
                os.replace(tmp.name, target)
            finally:
                Path(tmp.name).unlink(missing_ok=True)


def print_image(source):
    output = rendered(source)
    if output == source and portrait_path(source).is_file():
        return portrait_path(source)
    return output


def rendered(source):
    active = folder(source) / "current.jpg"
    return active.resolve() if active.is_file() else source


DEFAULT = (1.0, 0.5, 0.5)
OPENING = (763, 954)  # Includes the two-pixel antialiased edge of the white opening.


def origin(key):
    return (59, 59) if key.startswith("local-hack-partners") else (52, 53)


def crop_box(size, placement):
    zoom, cx, cy = placement
    width, height = size
    scale = min(width / OPENING[0], height / OPENING[1]) / max(1, zoom)
    w, h = OPENING[0] * scale, OPENING[1] * scale
    x = max(0, min(width - w, cx * width - w / 2))
    y = max(0, min(height - h, cy * height - h / 2))
    return x, y, min(width, x + w), min(height, y + h)


def rotate_photo(image, turns):
    operations = (None, Image.Transpose.ROTATE_270, Image.Transpose.ROTATE_180, Image.Transpose.ROTATE_90)
    operation = operations[turns % 4]
    return image.transpose(operation) if operation is not None else image


def placement(output):
    with Image.open(output) as im:
        value = im.getexif().get(270)
    saved = json.loads(value) if value else DEFAULT
    return tuple(saved[:3]), int(saved[3]) % 4 if len(saved) > 3 else 0


def apply(source, key, adjustment=None, turns=None):
    if turns is None:
        turns = int(portrait_path(source).is_file())
    directory = folder(source)
    active = directory / "current.jpg"
    if key is None:
        active.unlink(missing_ok=True)
        return
    if key not in LABELS:
        raise ValueError("Unknown frame")
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / (key + ".jpg")
    latest = directory / (key + ".latest")
    if adjustment is not None:
        target = directory / uuid.uuid4().hex / (key + ".jpg")
        target.parent.mkdir()
    elif latest.is_symlink():
        target = latest.resolve()
    if target.exists() and adjustment is None:
        with Image.open(target) as old:
            legacy = old.getexif().get(305) != "SELPHY Gallery edge coverage 2"
        if legacy:
            position, rotation = placement(target)
            return apply(source, key, position, rotation)
    if not target.exists():
        x, y = origin(key)
        with Image.open(ART / (key + ".jpeg")) as artwork, Image.open(source) as photo:
            result = artwork.convert("RGB")
            image = ImageOps.exif_transpose(photo).convert("RGB")
            image = rotate_photo(image, turns)
            position = adjustment or DEFAULT
            crop = image.resize(OPENING, Image.Resampling.LANCZOS, box=crop_box(image.size, position))
            exif = Image.Exif()
            exif[305] = "SELPHY Gallery edge coverage 2"
            exif[270] = json.dumps((*position, turns % 4))
            result.paste(crop, (x, y))
            with tempfile.NamedTemporaryFile(dir=directory, delete=False) as tmp:
                try:
                    result.save(tmp, format="JPEG", quality=96, subsampling=0, exif=exif)
                    tmp.flush()
                    os.replace(tmp.name, target)
                finally:
                    Path(tmp.name).unlink(missing_ok=True)
    link = directory / ".selection"
    link.unlink(missing_ok=True)
    if adjustment is not None:
        link.symlink_to(target.relative_to(directory))
        link.replace(latest)
    link.symlink_to(target.relative_to(directory))
    link.replace(active)
