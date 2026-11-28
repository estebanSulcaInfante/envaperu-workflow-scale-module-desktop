"""Render one 50 mm plant sticker into the TE200's native 203 dpi dot grid."""
import base64
from functools import lru_cache
from io import BytesIO
import os
from pathlib import Path
import re

from PIL import Image, ImageFont
import resvg_py

CELL = 400
PHYSICAL_HEIGHT = 382
_INK = re.compile(b"\x00+")


def _font_path():
    configured = os.environ.get("SCM_ARIAL_NARROW_BOLD")
    font = Path(configured) if configured else Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts" / "ARIALNB.TTF"
    if not font.is_file():
        raise ValueError("Instale Arial Narrow Bold o configure SCM_ARIAL_NARROW_BOLD para imprimir la etiqueta.")
    return str(font)


def _font_paths():
    """Return the three faces used by the approved E1 typography."""
    windows_fonts = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts"
    bold = Path(os.environ.get("SCM_ARIAL_BOLD", windows_fonts / "ARIALBD.TTF"))
    regular = Path(os.environ.get("SCM_ARIAL_REGULAR", windows_fonts / "ARIAL.TTF"))
    paths = (_font_path(), str(bold), str(regular))
    if not bold.is_file() or not regular.is_file():
        raise ValueError("Instale Arial, Arial Bold y Arial Narrow Bold para imprimir la etiqueta.")
    _check_font(paths[0])
    _check_face(paths[1], "bold")
    _check_face(paths[2], "regular")
    return paths


@lru_cache(maxsize=4)
def _check_font(path):
    family, style = ImageFont.truetype(path, 20).getname()
    if "arial" not in family.lower() or "narrow" not in (family + " " + style).lower() or "bold" not in style.lower():
        raise ValueError("El archivo configurado para la etiqueta debe ser Arial Narrow Bold.")


@lru_cache(maxsize=4)
def _check_face(path, expected_style):
    family, style = ImageFont.truetype(path, 20).getname()
    if family.lower() != "arial" or style.lower() != expected_style:
        raise ValueError(f"El archivo configurado para la etiqueta debe ser Arial {expected_style}.")


def check_station_font():
    """Check the print dependency before activating a station release."""
    _font_paths()


@lru_cache(maxsize=12)
def _raster(svg, fonts):
    png = resvg_py.svg_to_bytes(svg_string=svg,
                                width=CELL, height=CELL, dpi=96, background="white",
                                skip_system_fonts=True, font_files=list(fonts))
    with Image.open(BytesIO(png)) as image:
        return image.convert("L").point(lambda v: 255 if v >= 128 else 0, "1")


def compress_vertical(image, cuts):
    """Remove only declared blank gutters for the calibrated 382-dot profile.

    The source design is authored on a 400-dot cell. The TE200 profile read
    from the plant roll has 382 dots of usable page height, so the approved
    layout removes 19 dots from whitespace gutters. Never silently crop
    dynamic content: an occupied gutter is a render error and must be fixed in
    the layout or rejected before printer bytes are sent.
    """
    if not cuts:
        return image
    ordered = sorted((int(start), int(end)) for start, end in cuts)
    previous_end = 0
    for start, end in ordered:
        if start < 0 or end <= start or end > image.height or start < previous_end:
            raise ValueError("Intervalo de compresion E1 invalido")
        if image.crop((11, start, image.width - 11, end)).convert("L").getextrema() != (255, 255):
            raise ValueError(
                f"El contenido dinamico invade el gutter E1 {start}:{end}; no se recorta"
            )
        previous_end = end
    output = Image.new("1", (image.width, PHYSICAL_HEIGHT), 1)
    destination = 0
    cut_index = 0
    for source_y in range(image.height):
        while cut_index < len(ordered) and source_y >= ordered[cut_index][1]:
            cut_index += 1
        if cut_index < len(ordered):
            start, end = ordered[cut_index]
            if start <= source_y < end:
                continue
        if destination >= PHYSICAL_HEIGHT:
            raise ValueError("El raster E1 excede el perfil fisico de 382 puntos")
        output.paste(image.crop((0, source_y, image.width, source_y + 1)), (0, destination))
        destination += 1
    return output


def svg_commands(svg, x, *, cuts=None):
    """Emit black rectangles as ASCII TSPL, keeping spooler encoding and audit hashes intact."""
    raster = compress_vertical(_raster(svg, _font_paths()), cuts)
    data = raster.convert("L").tobytes()
    open_runs = {}
    commands = []
    for y in range(raster.height + 1):
        row = data[y * CELL:(y + 1) * CELL] if y < raster.height else b""
        spans = {match.span() for match in _INK.finditer(row)}
        for left, right in sorted(open_runs.keys() - spans):
            top = open_runs.pop((left, right))
            commands.append(f"BAR {x + left},{top},{right - left},{y - top}")
        for span in spans - open_runs.keys():
            open_runs[span] = y
    return "\r\n".join(commands)


def svg_preview(svg, *, cuts=None):
    """Display exactly the same dots as the TSPL, including on clients without Arial."""
    stream = BytesIO()
    raster = compress_vertical(_raster(svg, _font_paths()), cuts)
    raster.save(stream, format="PNG")
    encoded = base64.b64encode(stream.getvalue()).decode("ascii")
    return (f'<svg xmlns="http://www.w3.org/2000/svg" width="{CELL}" height="{raster.height}" '
            f'viewBox="0 0 {CELL} {raster.height}"><image width="{CELL}" height="{raster.height}" '
            f'href="data:image/png;base64,{encoded}"/></svg>')
