"""Station 1 label layout for a known date and a documentary final weight."""

from datetime import date
from decimal import Decimal, InvalidOperation
from html import escape
from textwrap import wrap


def _kg(value):
    try:
        number = Decimal(str(value))
    except InvalidOperation as error:
        raise ValueError("Peso inválido en la fuente histórica") from error
    if not number.is_finite() or number < 0:
        raise ValueError("Peso inválido en la fuente histórica")
    return f"{number:.3f}".replace(".", ",")


def regularized_weight_column(x, payload):
    if payload.get("document_type") != "PESAJE_HISTORICO" or payload.get("qr"):
        raise ValueError("La fuente no cumple el contrato de impresión histórica")
    measured_on = date.fromisoformat(payload["fecha_local_pesaje"]).strftime("%d/%m/%Y")
    produced_on = date.fromisoformat(payload["fecha_operativa"]).strftime("%d/%m/%Y")
    shift = {"DIA": "DÍA", "NOCHE": "NOCHE"}.get(payload["turno"])
    if shift is None:
        raise ValueError("Turno histórico inválido")
    articles = wrap(payload["pieza_color"], width=45)  # 8 dots por carácter, 384 útiles.
    if len(articles) > 4:
        raise ValueError("El nombre del artículo no cabe en el formato de Estación 1")

    fields = [
        (12, 1, 2, str(payload["codigo_manga"])),
        (39, 1, 1, f"F. OT: {produced_on}  TURNO: {shift}"),
        (58, 1, 1, f"F. PESAJE: {measured_on}"),
        (84, 2, 1, "PESO NETO FINAL (kg)"),
        (111, 3, 2, _kg(payload["peso_neto_real_kg"])),
        (184, 1, 1, f"BRUTO {_kg(payload['peso_bruto_kg'])} kg  TARA {_kg(payload['tara_kg'])} kg"),
        (218, 3, 1, "ENTREGA A ARMADO"),
        (249, 1, 1, "REGULARIZACIÓN HISTÓRICA"),
        *((274 + index * 18, 1, 1, name) for index, name in enumerate(articles)),
        (371, 1, 1, "PESAJE DOCUMENTAL"),
    ]
    font_widths = {1: 8, 2: 12, 3: 16}
    font_heights = {1: 12, 2: 20, 3: 24}
    tspl = [f"BOX {x + 1},2,{x + 398},398,2", f"BAR {x + 8},207,384,2"]
    svg = [f'<rect x="{x + 1}" y="2" width="397" height="396" fill="white" stroke="black" stroke-width="2"/>',
           f'<path d="M{x + 8},207h384" stroke="black" stroke-width="2"/>']
    for y, font, zoom, value in fields:
        width = font_widths[font] * zoom * len(value)
        if width > 384:
            raise ValueError("Un dato de pesaje rebasa la etiqueta")
        start = x + (400 - width) // 2 if zoom > 1 else x + 8
        safe = value.replace("\\", " ").replace('"', "'")
        tspl.append(f'TEXT {start},{y},"{font}",0,{zoom},{zoom},"{safe}"')
        height = font_heights[font] * zoom
        weight = "700" if font > 1 else "400"
        svg.append(f'<text x="{start}" y="{y + height}" font-family="monospace" font-weight="{weight}" font-size="{height}">{escape(safe)}</text>')
    return "\n".join(tspl), "".join(svg)
