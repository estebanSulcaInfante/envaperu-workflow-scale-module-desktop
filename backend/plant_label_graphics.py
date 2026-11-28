"""Render one 50 mm plant sticker into the TE200's native 203 dpi dot grid."""
import base64
from functools import lru_cache
from io import BytesIO
import os
from pathlib import Path
import re
from xml.etree import ElementTree as ET

from PIL import Image, ImageFont
import resvg_py

CELL = 400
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
    paths = [_font_path(), str(bold), str(regular)]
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
    _check_font(_font_path())
    _, bold, regular = _font_paths()
    _check_face(bold, "bold")
    _check_face(regular, "regular")


@lru_cache(maxsize=12)
def _raster(svg, font):
    _check_font(font)
    fonts = _font_paths()
    root = ET.fromstring(svg)
    for node in root.iter():
        if node.tag.rsplit("}", 1)[-1] in {"text", "tspan"}:
            role = node.get("data-font-role", "narrow")
            if role == "bold":
                node.set("font-family", "Arial")
                node.set("font-weight", "700")
                node.set("font-stretch", "normal")
            elif role == "regular":
                node.set("font-family", "Arial")
                node.set("font-weight", "400")
                node.set("font-stretch", "normal")
            else:
                node.set("font-family", "Arial Narrow, Arial")
                node.set("font-weight", "700")
                node.set("font-stretch", "condensed")
    png = resvg_py.svg_to_bytes(svg_string=ET.tostring(root, encoding="unicode"),
                                width=CELL, height=CELL, dpi=96, background="white",
                                skip_system_fonts=True, font_files=fonts)
    with Image.open(BytesIO(png)) as image:
        return image.convert("L").point(lambda v: 255 if v >= 128 else 0, "1")


def svg_commands(svg, x):
    """Emit black rectangles as ASCII TSPL, keeping spooler encoding and audit hashes intact."""
    data = _raster(svg, _font_path()).convert("L").tobytes()
    open_runs = {}
    commands = []
    for y in range(CELL + 1):
        row = data[y * CELL:(y + 1) * CELL]
        spans = {match.span() for match in _INK.finditer(row)}
        for left, right in sorted(open_runs.keys() - spans):
            top = open_runs.pop((left, right))
            commands.append(f"BAR {x + left},{top},{right - left},{y - top}")
        for span in spans - open_runs.keys():
            open_runs[span] = y
    return "\r\n".join(commands)


def svg_preview(svg):
    """Display exactly the same dots as the TSPL, including on clients without Arial."""
    stream = BytesIO()
    _raster(svg, _font_path()).save(stream, format="PNG")
    encoded = base64.b64encode(stream.getvalue()).decode("ascii")
    return (f'<svg xmlns="http://www.w3.org/2000/svg" width="{CELL}" height="{CELL}" '
            f'viewBox="0 0 {CELL} {CELL}"><image width="{CELL}" height="{CELL}" '
            f'href="data:image/png;base64,{encoded}"/></svg>')
