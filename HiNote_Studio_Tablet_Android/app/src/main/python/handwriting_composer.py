from __future__ import annotations

import copy
import json
import math
import random
import re
import unicodedata
from functools import lru_cache
from pathlib import Path
from pencilengine_width import width_level


LIST_RE = re.compile(
    r"^(?P<indent>(?:\t| {4})*)(?P<marker>•|\*|-|\d+[.)]|[A-Za-z][.)])(?P<gap>[ \t]+|$)(?P<body>.*)$"
)


@lru_cache(maxsize=1)
def _load_library_cached(path_str: str, mtime_ns: int, size: int):
    return json.loads(Path(path_str).read_text(encoding="utf-8"))


def load_library(path):
    path = Path(path).resolve()
    stat = path.stat()
    return _load_library_cached(str(path), stat.st_mtime_ns, stat.st_size)


class _Warnings(list):
    def append(self, message):
        if len(self) < 100 and message not in self:
            super().append(message)


def _base_advance(glyph, scale):
    return float(glyph.get("advance", 35.0)) * scale


def _glyph_visual_right(glyph, scale: float) -> float:
    bbox = glyph.get("bbox") or glyph.get("raw_bbox")
    if bbox and len(bbox) >= 3:
        return float(bbox[2]) * scale
    return _base_advance(glyph, scale)


def _glyph_visual_left(glyph, scale: float) -> float:
    bbox = glyph.get("bbox") or glyph.get("raw_bbox")
    if bbox and len(bbox) >= 1:
        return float(bbox[0]) * scale
    return 0.0


def _is_narrow_char(ch: str) -> bool:
    return ch in "ilIjtfr1'\".,;:!|`"


def _interletter_gap(prev_item: dict, curr_item: dict, letter_spacing: float) -> float:
    """Visible ink-to-ink gap for adjacent letters in the same word.

    V19 deliberately separates *letter spacing* from *word spacing*.
    The returned value is a visual blank gap, not an origin-to-origin advance.
    This makes narrow glyphs (i/l/t/1) behave like the rest of the alphabet
    without collapsing wider glyphs or hiding spaces between words.
    """
    prev_scale = float(prev_item.get("scale", 1.0))
    curr_scale = float(curr_item.get("scale", 1.0))
    avg_scale = (prev_scale + curr_scale) / 2.0
    prev_ch = prev_item.get("ch", "")
    curr_ch = curr_item.get("ch", "")

    # Neutral visual gap at Letras=0. The UI value now has a direct and
    # predictable effect instead of being blended with historical advances.
    gap = (4.8 + float(letter_spacing) * 0.72) * avg_scale

    # Narrow letters need only a small optical correction, never a collapse.
    if _is_narrow_char(prev_ch):
        gap -= 0.45 * avg_scale
    if _is_narrow_char(curr_ch):
        gap -= 0.45 * avg_scale

    # Closing punctuation hugs the previous glyph slightly; opening marks hug
    # the next one. After sentence punctuation we leave a touch more air.
    if curr_ch in ".,;:!?)]}>»":
        gap -= 1.15 * avg_scale
    if prev_ch in "([<{«¿¡":
        gap -= 0.85 * avg_scale
    if prev_ch in ".,;:!?":
        gap += 0.65 * avg_scale

    # Keep a safe minimum so Huawei never receives visibly colliding glyphs.
    return max(1.6 * avg_scale, min(11.0 * avg_scale, gap))


def _pair_origin_delta(prev_item: dict, curr_item: dict, visible_gap: float) -> float:
    """Origin delta needed to leave ``visible_gap`` between actual ink bounds."""
    prev_right = float(prev_item.get("visual_right", 0.0))
    curr_left = float(curr_item.get("visual_left", 0.0))
    return prev_right - curr_left + float(visible_gap)


def _new_page(page_number: int):

    return {"page_number": page_number, "placements": [], "strokes": []}


def _page_view(composition: dict, page_index: int) -> dict:
    page = composition["pages"][page_index]
    return {
        "format": "hinote-composed-page-v5-rich",
        "text": composition.get("text", ""),
        "source_glyph_library": composition.get("source_glyph_library"),
        "layout": copy.deepcopy(composition["layout"]),
        "page_number": page["page_number"],
        "placements": page["placements"],
        "strokes": page["strokes"],
        "warnings": composition.get("warnings", []),
    }


def page_view(composition: dict, page_index: int) -> dict:
    return _page_view(composition, page_index)


def _grid_step_from_library(lib: dict) -> float:
    coord = lib.get("coordinate_system", {})
    gy = coord.get("grid_dy")
    if gy:
        return float(gy) / 2.0
    gx = coord.get("grid_dx")
    if gx:
        return float(gx) / 2.0
    return 59.5


def _indent_level(indent: str) -> int:
    tabs = indent.count("\t")
    spaces = len(indent.replace("\t", ""))
    return tabs + spaces // 4


def _style_from_marker(marker: str) -> str:
    if marker == "•":
        return "bullet"
    if marker == "-":
        return "dash"
    if marker == "*":
        return "asterisk"
    if marker and marker[0].isdigit():
        return "num_paren" if marker.endswith(")") else "num_dot"
    if marker and marker[0].isalpha():
        prefix = "alpha_upper" if marker[0].isupper() else "alpha_lower"
        return prefix + ("_paren" if marker.endswith(")") else "_dot")
    return "plain"


def document_from_plain_text(text: str, scale: float = 1.0) -> dict:
    paragraphs = []
    default_ink = {"color": "#000000", "opacity": 100.0}
    for line in text.split("\n"):
        m = LIST_RE.match(line)
        if m:
            marker = m.group("marker")
            body = m.group("body")
            paragraphs.append({
                "segments": [{"text": body, "scale": float(scale), **default_ink}],
                "list": {
                    "marker": marker,
                    "style": _style_from_marker(marker),
                    "level": _indent_level(m.group("indent")),
                    "marker_scale": float(scale),
                    "marker_color": "#000000",
                    "marker_opacity": 100.0,
                },
            })
        else:
            paragraphs.append({"segments": [{"text": line, "scale": float(scale), **default_ink}], "list": None})
    if not paragraphs:
        paragraphs = [{"segments": [{"text": "", "scale": float(scale), **default_ink}], "list": None}]
    return {"paragraphs": paragraphs, "plain_text": text}


def _normalize_hex_color(value: str | None) -> str:
    raw = str(value or "#000000").strip()
    if raw.startswith("#"):
        raw = raw[1:]
    if len(raw) == 3:
        raw = "".join(ch * 2 for ch in raw)
    if len(raw) != 6 or any(ch not in "0123456789abcdefABCDEF" for ch in raw):
        return "#000000"
    return "#" + raw.upper()


def _flatten_segments(segments: list[dict], base_scale: float) -> list[dict]:
    for seg in segments or []:
        body_scale = max(0.35, float(seg.get("scale", 1.0)) * base_scale)
        script = seg.get("script")
        seg_scale = body_scale * (0.65 if script in ("sub", "sup") else 1.0)
        color = _normalize_hex_color(seg.get("color", "#000000"))
        opacity = max(1.0, min(100.0, float(seg.get("opacity", 100.0))))
        for ch in unicodedata.normalize("NFC", str(seg.get("text", ""))):
            yield {"ch": ch, "scale": seg_scale, "color": color, "opacity": opacity,
                   "thickness": width_level(seg.get("thickness", 0)),
                   "body_scale": body_scale, "script": script, **{k: seg.get(k) is True for k in ("bold", "italic", "underline")}}


def _source_offsets(segments):
    """Offsets refer to the editor's original UTF-16 text, before NFC shaping."""
    offset = 0
    for seg in segments:
        raw = str(seg.get("text", ""))
        normalized = unicodedata.normalize("NFC", raw)
        if raw == normalized:
            for ch in raw:
                yield offset
                offset += 2 if ord(ch) > 0xFFFF else 1
            continue
        cluster, start = [], offset
        for ch in raw:
            joins = bool(cluster) and (unicodedata.category(ch).startswith("M") or
                0x1100 <= ord(ch) <= 0x11FF and unicodedata.normalize("NFC", "".join(cluster)+ch) != unicodedata.normalize("NFC", "".join(cluster))+ch)
            if cluster and not joins:
                for _ in unicodedata.normalize("NFC", "".join(cluster)): yield start
                cluster = []
            if not cluster: start = offset
            cluster.append(ch)
            offset += 2 if ord(ch) > 0xFFFF else 1
        for _ in unicodedata.normalize("NFC", "".join(cluster)): yield start


def _choose_char_items(chars: list[dict], glyphs: dict, rng: random.Random, word_spacing: float, warnings: list[str]):
    for c in chars:
        ch = c["ch"]
        scale = c["scale"]
        color = _normalize_hex_color(c.get("color", "#000000"))
        opacity = max(1.0, min(100.0, float(c.get("opacity", 100.0))))
        if ch == "\n":
            yield {"kind": "break", "ch": ch, "scale": scale}
        elif ch == "\t":
            yield {"kind": "space", "ch": ch, "scale": scale, "width": word_spacing * scale * 4.0, "color": color, "opacity": opacity, "underline": c.get("underline",False)}
        elif ch.isspace():
            yield {"kind": "space", "ch": ch, "scale": scale, "width": word_spacing * scale, "color": color, "opacity": opacity, "underline": c.get("underline",False)}
        else:
            variants = glyphs.get(ch)
            if not variants:
                warnings.append(f"Sin glifo para {ch!r}; se dejó espacio.")
                yield {"kind": "space", "ch": ch, "scale": scale, "width": 28.0 * scale, "color": color, "opacity": opacity}
                continue
            variant_index = rng.randrange(len(variants))
            glyph = variants[variant_index]
            yield {
                "kind": "glyph",
                "ch": ch,
                "scale": scale,
                "variant": variant_index,
                "glyph": glyph,
                "advance": _base_advance(glyph, scale),
                "visual_left": _glyph_visual_left(glyph, scale) - (max(0, (glyph.get("bbox") or [0,0,0,0])[3])*.2*scale if c.get("italic") else 0),
                "visual_right": _glyph_visual_right(glyph, scale) - (min(0, (glyph.get("bbox") or [0,0,0,0])[1])*.2*scale if c.get("italic") else 0),
                "color": color,
                "opacity": opacity,
                "thickness": c.get("thickness", 0),
                "body_scale": c.get("body_scale", scale),
                "script": c.get("script"),
                # Coordinates shrink; calibrated/native pen widths do not.
                "width_scale": 1.5 if c.get("bold") else 1,
                "italic": c.get("italic", False), "underline": c.get("underline", False),
                "baseline_shift": (-25 if c.get("script") == "sup" else 11 if c.get("script") == "sub" else 0) * c.get("body_scale", scale),
            }


def _tokenize_items(items: list[dict]) -> list[list[dict]]:
    if not items:
        return []
    tokens = []
    current = [items[0]]
    current_space = items[0]["kind"] == "space"
    for item in items[1:]:
        is_space = item["kind"] == "space"
        if is_space == current_space:
            current.append(item)
        else:
            tokens.append(current)
            current = [item]
            current_space = is_space
    tokens.append(current)
    return tokens


def _sequence_metrics(items: list[dict], letter_spacing: float) -> tuple[float, float, float]:
    """Return logical/visual extents using real visible gaps.

    Crucially, a space is measured from the *right edge of the previous ink* to
    the *left edge of the next ink*. Older versions advanced only from the
    previous glyph origin, which made a 26-unit word space visually disappear.
    """
    origin_x = 0.0
    visual_left = 0.0
    visual_right = 0.0
    seen = False
    prev_glyph = None
    pending_space = 0.0

    for item in items:
        if item["kind"] == "space":
            pending_space += float(item["width"])
            continue

        if prev_glyph is None:
            # Leading spaces remain meaningful.
            origin_x += pending_space
        else:
            if pending_space > 0.0:
                gap = pending_space
            else:
                gap = _interletter_gap(prev_glyph, item, letter_spacing)
            origin_x += _pair_origin_delta(prev_glyph, item, gap)
        pending_space = 0.0

        left = origin_x + float(item["visual_left"])
        right = origin_x + float(item["visual_right"])
        if not seen:
            visual_left, visual_right = left, right
            seen = True
        else:
            visual_left = min(visual_left, left)
            visual_right = max(visual_right, right)
        prev_glyph = item

    if not seen:
        return pending_space, 0.0, pending_space

    # Trailing spaces extend the logical line but not the visible ink.
    logical_right = max(visual_right, origin_x + float(prev_glyph.get("visual_right", 0.0))) + pending_space
    return logical_right, visual_left, visual_right

def _token_width(token: list[dict], letter_spacing: float) -> float:
    if not token:
        return 0.0
    if token[0]["kind"] == "space":
        return sum(float(i["width"]) for i in token)
    logical, _left, visual_right = _sequence_metrics(token, letter_spacing)
    return max(logical, visual_right)


def _trim_trailing_spaces(items: list[dict]) -> list[dict]:
    out = list(items)
    while out and out[-1]["kind"] == "space":
        out.pop()
    return out


def _layout_paragraph_lines(items, first_x, continuation_x, right_limit, letter_spacing):
    """Greedy wrapping using real ink bounds, buffering at most a line of a word."""
    current, word = [], []
    pending_space = None
    start_x, first = first_x, True
    long_word = False
    emitted = False
    ended_with_break = False
    empty_offset = 0
    def fits(sequence, x):
        return x + _sequence_metrics(sequence, letter_spacing)[2] <= right_limit
    def flush():
        nonlocal current, start_x, first, emitted
        line = {"items": current, "start_x": start_x, "first": first,
                "source_offset": current[0].get("source_offset", empty_offset) if current else empty_offset}
        current, start_x, first, emitted = [], continuation_x, False, True
        return line
    def place_word():
        nonlocal current, word, pending_space
        if not current and pending_space:
            yield from place_leading_space()
        candidate = current + ([pending_space] if pending_space else []) + word
        if current and not fits(candidate, start_x):
            yield flush()
            candidate = word
        current = candidate
        word, pending_space = [], None
    def place_leading_space():
        nonlocal current, pending_space
        # Preserve explicit paragraph indentation. Consume very wide whitespace
        # as empty wrapped lines instead of moving ink beyond the page boundary.
        space, pending_space = pending_space, None
        width = float(space['width'])
        while width >= max(1.0, right_limit - start_x):
            available = max(1.0, right_limit - start_x)
            current = [{**space, 'width': available}]
            width -= available
            yield flush()
        if width > 0:
            current = [{**space, 'width': width}]
    for item in items:
        ended_with_break = item["kind"] == "break"
        if ended_with_break:
            if word:
                yield from place_word()
            pending_space = None
            long_word = False
            yield flush()
            empty_offset = item.get("source_offset", empty_offset) + 1
            continue
        if item["kind"] == "space":
            if word:
                yield from place_word()
            long_word = False
            if pending_space is None:
                pending_space = dict(item)
            else:
                pending_space["width"] += item["width"]
                pending_space["underline"] = pending_space.get("underline",False) and item.get("underline",False)
            continue
        if item["kind"] == "inline":
            if word:
                yield from place_word()
            word = [item]
            yield from place_word()
            long_word = False
            continue
        if long_word:
            if current and not fits(current + [item], start_x):
                yield flush()
            current.append(item)
            continue
        word.append(item)
        if not fits(word, continuation_x):
            if current:
                yield flush()
            elif pending_space:
                yield from place_leading_space()
            pending_space = None
            for letter in word:
                if current and not fits(current + [letter], start_x):
                    yield flush()
                current.append(letter)
            word = []
            long_word = True
    if word:
        yield from place_word()
    if current or not emitted or ended_with_break:
        yield flush()


def _table_item(table, rows, indexes, width, height, offset, lib, letter_spacing):
    from table_composer import GRID, draw_row, draw_borders
    def draw(x, y, page, rng):
        positioned = dict(table, left=x/GRID)
        top, boundaries = y, []
        for i in indexes:
            row = rows[i]
            draw_row(positioned, row, y, page, lib, letter_spacing, rng)
            y += row["height"]
            boundaries.append(y)
        draw_borders(positioned, top, boundaries, page, indexes)
    anchor = min(GRID, height)
    return {"kind":"inline", "ch":"\ufffc", "visual_left":0, "visual_right":width,
            "above":anchor, "below":height-anchor, "draw":draw, "source_offset":offset}


def _paragraph_items(segments, lib, glyph_rng, seed, base_scale, word_spacing,
                     letter_spacing, warnings, check, max_height):
    from math_graph_composer import plan_object, draw_object
    from table_composer import GRID, plan_row
    offset = 0
    for seg in segments:
        check()
        if seg.get("imageAnchor"):
            offset += 1
            continue
        obj, table = seg.get("object"), seg.get("table")
        if obj:
            box = plan_object(obj, lib, seed+offset, warnings, check)
            width, height = box.width, box.bottom
            anchor = getattr(box, "inline_baseline", height/2)
            def draw(x, y, page, rng, obj=obj, box=box):
                draw_object(dict(obj, left=x/GRID), box, y, page)
        elif table:
            rows = [plan_row(table, row, lib, i, seed, word_spacing, letter_spacing, warnings, check)
                    for i, row in enumerate(table["rows"])]
            width = sum(table["widths"])*GRID
            repeat_header = table.get("repeat_header", True)
            chunk, height = [], 0
            for i, row in enumerate(rows):
                if chunk and height+row["height"] > max_height:
                    yield _table_item(table, rows, chunk, width, height, offset, lib, letter_spacing)
                    yield {"kind":"break", "source_offset":offset}
                    chunk = [0] if repeat_header else []
                    height = rows[0]["height"] if repeat_header else 0
                if height+row["height"] > max_height:
                    raise ValueError("Tabla: una fila y su encabezado superan la altura de la página.")
                chunk.append(i)
                height += row["height"]
            yield _table_item(table, rows, chunk, width, height, offset, lib, letter_spacing)
            offset += 1
            continue
        else:
            chars = _flatten_segments([seg], base_scale)
            for item, pos in zip(_choose_char_items(chars, lib["glyphs"], glyph_rng, word_spacing, warnings),
                                 _source_offsets([seg])):
                yield dict(item, source_offset=offset+pos)
            offset += len(seg.get("text","").encode("utf-16-le"))//2
            continue
        if height > max_height:
            raise ValueError("La fórmula o gráfica supera la altura de una página.")
        yield {"kind":"inline", "ch":"\ufffc", "visual_left":0, "visual_right":width,
               "above":anchor, "below":height-anchor, "draw":draw, "source_offset":offset}
        offset += 1


def _line_max_scale(items: list[dict], marker_scale: float | None = None) -> float:
    values = [float(i.get("body_scale", i.get("scale", 1.0))) for i in items if i.get("kind") == "glyph"]
    if marker_scale:
        values.append(float(marker_scale))
    return max(values) if values else 1.0


def _rows_for_scale(scale: float, minimum_rows: int, auto_line_spacing: bool) -> int:
    rows = max(1, int(minimum_rows))
    if not auto_line_spacing:
        return rows
    if scale > 1.75:
        return max(rows, 3)
    if scale > 1.35:
        return max(rows, 2)
    return rows


def _place_glyph_sequence(
    sequence: list[dict],
    x: float,
    baseline_y: float,
    page: dict,
    placement_y_offsets: dict,
    letter_spacing: float,
    jitter_x: float,
    jitter_y: float,
    rng: random.Random,
):
    origin_x = float(x)
    underlines = []
    prev_glyph = None
    pending_space = 0.0

    for item in sequence:
        if item["kind"] == "space":
            pending_space += float(item["width"])
            if not item.get("underline") and underlines and underlines[-1][3] is not None:
                underlines.append([0,0,0,None,None])
            continue

        if prev_glyph is None:
            origin_x += pending_space
        else:
            gap = pending_space if pending_space > 0.0 else _interletter_gap(prev_glyph, item, letter_spacing)
            origin_x += _pair_origin_delta(prev_glyph, item, gap)
        pending_space = 0.0

        if item["kind"] == "inline":
            item["draw"](origin_x, baseline_y-item["above"], page, rng)
            prev_glyph = item
            continue
        ch = item["ch"]
        scale = item["scale"]
        glyph = item["glyph"]
        dx = rng.uniform(-jitter_x, jitter_x) * scale if jitter_x else 0.0
        dy = rng.uniform(-jitter_y, jitter_y) * scale if jitter_y else 0.0
        glyph_x = origin_x + dx + float(item.get("origin_shift", 0))
        y_offset = float(placement_y_offsets.get(ch, 0.0)) * scale
        glyph_baseline = baseline_y + dy + y_offset + float(item.get("baseline_shift", 0))

        page["placements"].append({
            "char": ch,
            "variant": item["variant"],
            "x": glyph_x,
            "baseline_y": glyph_baseline,
            "advance": item["advance"],
            "scale": scale,
            "color": item.get("color", "#000000"),
            "opacity": float(item.get("opacity", 100.0)),
        })

        for source_stroke in glyph["strokes"]:
            points = []
            for p in source_stroke["points"]:
                points.append({
                    "x": float(glyph_x + (p["x"] - (.2*p["y"] if item.get("italic") else 0)) * scale),
                    "y": float(glyph_baseline + p["y"] * scale),
                    "t": int(p.get("dt", p.get("t", 0))),
                    "pressure": float(p["pressure"]),
                    "extra1": float(p["extra1"]),
                    "extra2": float(p["extra2"]),
                    "extra3": float(p["extra3"]),
                    "state": int(p["state"]),
                    "index": float(p["index"]),
                })
            page["strokes"].append({
                "char": ch,
                "variant": item["variant"],
                "source_stroke": source_stroke.get("source_stroke"),
                "header_hex": source_stroke.get("header_hex"),
                "metadata_hex": source_stroke.get("metadata_hex"),
                "point_header_hex": source_stroke.get("point_header_hex"),
                "color": item.get("color", "#000000"),
                "opacity": float(item.get("opacity", 100.0)),
                "thickness": item.get("thickness", 0),
                "width_scale": item.get("width_scale", 1),
                "points": points,
            })

        if item.get("underline") and glyph["strokes"]:
            underline_y = baseline_y + float(item.get("baseline_shift", 0)) + 9 * scale
            ink = (item.get("color", "#000000"), item.get("opacity", 100), item.get("thickness", 0), item.get("width_scale", 1))
            left, right = glyph_x+item["visual_left"], glyph_x+item["visual_right"]
            if underlines and underlines[-1][3] == ink and abs(underlines[-1][2]-underline_y)<.01:
                underlines[-1][1] = right
            else: underlines.append([left, right, underline_y, ink, glyph["strokes"][0]])
        elif underlines and underlines[-1][3] is not None:
            underlines.append([0,0,0,None,None])
        prev_glyph = item

    for left, right, uy, ink, source in underlines:
        if ink is None: continue
        stroke = copy.deepcopy(source)
        sample = source["points"][0]
        stroke.update(char="_", color=ink[0], opacity=ink[1], thickness=ink[2], width_scale=ink[3],
                      points=[{**sample, "x": left, "y": uy}, {**sample, "x": max(left+1,right), "y": uy, "t": 12}])
        page["strokes"].append(stroke)
    if prev_glyph is None:
        return origin_x + pending_space
    return max(origin_x + float(prev_glyph.get("visual_right", 0.0)) + pending_space, x)


def _canonicalize_pencilengine_strokes(page: dict) -> None:
    """Make every generated PencilEngine record a self-contained valid stroke.

    Huawei sometimes splits one handwritten pen stroke into several internal
    records. Calibration fragments can therefore begin with state=6 and index
    15, 20, ... . Reusing those fragments verbatim works in our matplotlib
    preview but Huawei may treat them as a continuation of a non-existent
    previous record, which is exactly what caused thin ``l`` strokes to vanish
    and multi-part ``Y`` glyphs to be clipped.

    Generated notes have no reason to preserve those chunk boundaries, so each
    output record is normalized to begin/end cleanly and uses a local index.
    Geometry, pressure, tilt/extras, color and opacity are untouched.
    """
    for stroke in page.get("strokes", []):
        if stroke.get("native_segment"):
            continue
        pts = stroke.get("points", [])
        n = len(pts)
        if not n:
            continue
        for i, pt in enumerate(pts):
            pt["index"] = float(i)
            if n == 1:
                pt["state"] = 4
            elif i == 0:
                pt["state"] = 4
            elif i == n - 1:
                pt["state"] = 5
            else:
                pt["state"] = 6


def compose_document(

    library_path,
    document: dict,
    *,
    seed=12345,
    page_width=1000.0,
    page_height=1600.0,
    margin_left=80.0,
    margin_right=80.0,
    margin_top=115.0,
    margin_bottom=55.0,
    base_scale=1.0,
    line_grid_rows=1,
    letter_spacing=0.0,
    word_spacing=26.0,
    jitter_x=0.12,
    jitter_y=0.0,
    snap_to_grid=True,
    grid_step=None,
    wrap_tolerance=5.0,
    list_indent_squares=1,
    auto_line_spacing=True,
    page_sink=None,
    check_cancelled=None,
    max_pages=500,
    library_data=None,
    resume_state=None,
    checkpoint_sink=None,
):
    """Compose a rich document into Huawei PencilEngine-ready stroke geometry.

    A segment scale of 1.0 means exactly the calibration handwriting size.
    List markers are centered inside grid cells; ``list_indent_squares`` is the
    number of blank grid cells to leave before the marker cell.
    """
    lib = library_data if library_data is not None else load_library(library_path)
    glyphs = lib["glyphs"]
    placement_y_offsets = lib.get("placement_y_offsets", {})
    grid_step = float(grid_step if grid_step is not None else _grid_step_from_library(lib))
    line_grid_rows = max(1, int(line_grid_rows))
    list_indent_squares = max(0, int(list_indent_squares))
    base_scale = max(0.35, float(base_scale))

    rng = random.Random(seed)
    warnings = _Warnings()
    pages = []
    current_page = _new_page(1)
    glyph_rng = random.Random(seed)
    check = check_cancelled or (lambda: None)
    baseline_y = float(margin_top)
    bottom_limit = float(page_height) - float(margin_bottom)
    table_bottom = None
    start_index = 0
    source_point = {"line": 0, "offset": 0}
    if resume_state:
        def tuples(value):
            return tuple(tuples(v) for v in value) if isinstance(value, list) else value
        start_index = resume_state["index"]
        current_page = copy.deepcopy(resume_state["page"])
        baseline_y = resume_state["baseline_y"]
        table_bottom = resume_state["table_bottom"]
        rng.setstate(tuples(resume_state["rng"]))
        glyph_rng.setstate(tuples(resume_state["glyph_rng"]))
        warnings.extend(resume_state["warnings"])

    def page():
        return current_page
    def finish_page():
        check()
        current_page["source_end"] = dict(source_point)
        _canonicalize_pencilengine_strokes(current_page)
        if page_sink is None:
            pages.append(current_page)
        else:
            page_sink(current_page)
    def new_page():
        nonlocal baseline_y, current_page, table_bottom
        if current_page["page_number"] >= max_pages:
            raise ValueError(f"El documento supera {max_pages} páginas; divídelo en notas más pequeñas.")
        finish_page()
        if current_page["page_number"] >= max_pages:
            raise ValueError(f"El documento supera {max_pages} páginas; divídelo en notas más pequeñas.")
        current_page = _new_page(current_page["page_number"] + 1)
        baseline_y = float(margin_top)
        table_bottom = None

    paragraphs = document.get("paragraphs", [])
    if not paragraphs:
        paragraphs = [{"segments": [{"text": "", "scale": 1.0}], "list": None}]

    # Page insertions do not split a paragraph/list item or a table in the editor.
    # Interleave whole PDF pages at physical page boundaries, including a wrap
    # inside one paragraph or between table rows. Coordinates and RNG stay intact.
    anchored_pdfs = sorted((dict(p["pdf"]) for p in paragraphs
        if p.get("type") == "pdf" and "after_page" in p["pdf"]), key=lambda p: p["after_page"])
    pending_pdfs = [p for p in anchored_pdfs if p["after_page"] >= current_page["page_number"]-1]
    emit_content_page = finish_page
    def finish_page():
        nonlocal current_page
        emit_content_page()
        while pending_pdfs and pending_pdfs[0]["after_page"] <= current_page["page_number"]-1:
            check()
            if current_page["page_number"] >= max_pages:
                raise ValueError(f"El documento supera {max_pages} páginas; divídelo en notas más pequeñas.")
            current_page = _new_page(current_page["page_number"]+1)
            current_page["pdf"] = pending_pdfs.pop(0)
            emit_content_page()

    consumed = set()
    checkpoint_page = -1
    for paragraph_index, para in enumerate(paragraphs):
        if paragraph_index < start_index or paragraph_index in consumed: continue
        if para.get("type") == "pdf" and "after_page" in para["pdf"]: continue
        if para.get("pdf_gap") and not any(s.get("text") for s in para.get("segments", [])): continue
        check()
        source_point = {"line": paragraph_index, "offset": 0}
        # One checkpoint per page, only at safe paragraph/group boundaries.
        # The partial page and both RNGs make a resumed result byte-identical.
        if checkpoint_sink and current_page["page_number"] != checkpoint_page:
            checkpoint_sink({"index": paragraph_index, "page": current_page,
                "baseline_y": baseline_y, "table_bottom": table_bottom,
                "rng": rng.getstate(), "glyph_rng": glyph_rng.getstate(), "warnings": warnings})
            checkpoint_page = current_page["page_number"]
        if para.get("type") == "pdf":
            if current_page["strokes"] or current_page.get("pdf"): new_page()
            for _ in range(para["pdf"].get("blank_before", 0)): new_page()
            current_page["pdf"] = dict(para["pdf"])
            source_point = {"line": paragraph_index+1, "offset": 0}
            continue
        if current_page.get("pdf"):
            if paragraph_index == len(paragraphs)-1 and not para.get("type") and not any(seg.get("text") for seg in para.get("segments",[])): continue
            new_page()
        if para.get("pdf_gap") and current_page["strokes"]:
            new_page()
        if para.get("type") in ("formula", "graph"):
            from math_graph_composer import plan_object, draw_object
            from table_composer import GRID, HALF
            group = [para["object"]]
            following = paragraph_index + 1
            while following < len(paragraphs):
                other = paragraphs[following]
                if other.get("type") not in ("formula", "graph") or not other["object"].get("beside", False): break
                group.append(other["object"]); consumed.add(following); following += 1
            for i, obj in enumerate(group):
                for previous in group[:i]:
                    if max(obj["left"], previous["left"]) < min(obj["left"]+obj["width"], previous["left"]+previous["width"]) - .001:
                        raise ValueError("Los elementos colocados lado a lado se superponen. Ajusta Izquierda y Ancho.")
            plans = [plan_object(obj, lib, seed+paragraph_index*977+i, warnings, check) for i,obj in enumerate(group)]
            height = max(box.bottom+obj.get("gap",0)*GRID for obj,box in zip(group,plans))
            top = GRID if not current_page["strokes"] else math.ceil(baseline_y/HALF)*HALF
            limit = math.floor(bottom_limit/HALF)*HALF
            if height > limit-GRID+.001:
                raise ValueError("La fórmula o gráfica no cabe completa en una hoja. Reduce su tamaño o su altura.")
            if top+height > limit+.001:
                if current_page["strokes"]: new_page()
                top = GRID
            for obj,box in zip(group,plans): draw_object(obj,box,top+obj.get("gap",0)*GRID,page())
            table_bottom = top+height; baseline_y = table_bottom+GRID
            source_point = {"line": following, "offset": 0}
            continue
        if para.get("type") == "table":
            from table_composer import GRID, HALF, validate_table, plan_row, draw_row, draw_borders
            table = validate_table(para["table"])
            top = GRID if not current_page["strokes"] else math.ceil(baseline_y / HALF) * HALF
            top += table.get("gap", 0) * GRID
            limit = math.floor(bottom_limit / HALF) * HALF
            repeated = bool(table.get("repeat_header", True)) and len(table["rows"]) > 1
            def prepare_row(i):
                return plan_row(table, table["rows"][i], lib, i, seed, float(word_spacing), float(letter_spacing), warnings, check)
            header = prepare_row(0)
            first_body = prepare_row(1) if repeated else None
            first_height = header["height"] + (first_body["height"] if first_body else 0)
            if first_height > limit - GRID + .001:
                raise ValueError("Tabla: una fila completa y su encabezado no caben en una hoja. Usa Compacta, amplía columnas, divide el contenido en filas o desactiva Repetir encabezado.")
            if top + first_height > limit + .001:
                if current_page["strokes"]: new_page()
                top = GRID
            y, boundaries, indexes = top, [], []
            for i in range(len(table["rows"])):
                check()
                row = header if i == 0 else first_body if i == 1 and first_body else prepare_row(i)
                required = row["height"] + (header["height"] if repeated and i else 0)
                if required > limit - GRID + .001:
                    raise ValueError(f"Tabla, fila {i+1}: no cabe completa en una hoja. Usa Compacta, amplía las columnas o reparte su contenido en más filas.")
                if y + row["height"] > limit + .001:
                    draw_borders(table, top, boundaries, page(), indexes)
                    source_point = {"line": paragraph_index, "offset": 0, "row": i}
                    new_page()
                    top = y = GRID
                    boundaries, indexes = [], []
                    if repeated:
                        draw_row(table, header, y, page(), lib, float(letter_spacing), rng)
                        y += header["height"]; boundaries.append(y); indexes.append(0)
                draw_row(table, row, y, page(), lib, float(letter_spacing), rng)
                y += row["height"]; boundaries.append(y); indexes.append(i)
            draw_borders(table, top, boundaries, page(), indexes)
            baseline_y = y + GRID
            table_bottom = y
            source_point = {"line": paragraph_index+1, "offset": 0}
            continue
        list_info = para.get("list") or None
        items = _paragraph_items(para.get("segments", []), lib, glyph_rng, seed+paragraph_index*977,
                                 base_scale, float(word_spacing), float(letter_spacing), warnings,
                                 check, bottom_limit-grid_step)

        marker_items = []
        marker_scale = 1.0 * base_scale
        level = 0
        if list_info:
            level = min(8, max(0, int(list_info.get("level", 0))))
            marker_scale = max(0.35, float(list_info.get("marker_scale", 1.0)) * base_scale)
            marker_color = _normalize_hex_color(list_info.get("marker_color", "#000000"))
            marker_opacity = max(1.0, min(100.0, float(list_info.get("marker_opacity", 100.0))))
            marker_chars = [{"ch": ch, "scale": marker_scale, "color": marker_color, "opacity": marker_opacity,
                             "thickness": width_level(list_info.get("marker_thickness", 0)), **{k: list_info.get("marker_"+k) is True for k in ("bold", "italic", "underline")}} for ch in str(list_info.get("marker", "•"))]
            marker_items = list(_choose_char_items(marker_chars, glyphs, glyph_rng, float(word_spacing), warnings))

            # V13: each logical list group can carry its own base indentation.
            # This lets one numbered list start at square 0 while an independent
            # bullet list starts at square 1, without moving all lists together.
            para_indent = max(0, int(list_info.get("base_indent_squares", list_indent_squares)))
            indent = max(0, min(12, float(list_info.get("indent_squares", para_indent + level))))
            marker_left_edge = indent * grid_step
            _logical, marker_left, marker_right = _sequence_metrics(marker_items, float(letter_spacing))
            marker_width = max(grid_step, marker_right - marker_left + 12)
            marker_center = marker_left_edge + marker_width / 2
            body_start_x = marker_left_edge + marker_width + 14.0
            first_x = body_start_x
            continuation_x = body_start_x
        else:
            marker_center = None
            first_x = float(margin_left) + max(0, min(12, float(para.get("indent_squares", 0)))) * grid_step
            exit_info = para.get("list_exit")
            if exit_info:
                first_x = float(exit_info["indent"]) * grid_step
                if exit_info["stage"] == "body":
                    exit_chars = _flatten_segments([{**exit_info["style"], "text":exit_info["marker"]}], base_scale)
                    exit_items = list(_choose_char_items(exit_chars, glyphs, random.Random(seed), float(word_spacing), warnings))
                    _, left, right = _sequence_metrics(exit_items, float(letter_spacing))
                    first_x += max(grid_step, right-left+12)+14
            continuation_x = first_x

        right_limit = float(page_width) - float(margin_right) + float(wrap_tolerance) - 4.0
        lines = _layout_paragraph_lines(items, first_x, continuation_x, right_limit, float(letter_spacing))

        for line_idx, line in enumerate(lines):
            check()
            max_scale = _line_max_scale(line["items"], marker_scale if list_info and not list_info.get("hide_marker") and line_idx == 0 else None)
            rows = _rows_for_scale(max_scale, line_grid_rows, auto_line_spacing)

            if table_bottom is not None:
                # Tables can end halfway through a square. Resume ordinary text
                # in a complete square, on the same baseline lattice used before
                # the table, rather than inheriting its half-square position.
                phase = float(margin_top) % grid_step
                if phase < .000001: phase = grid_step
                baseline_y = math.ceil(table_bottom / grid_step - .000001) * grid_step + phase
                top_ink = min((
                    ((i["glyph"].get("bbox") or i["glyph"].get("raw_bbox") or [0, 0, 0, 0])[1]
                     + float(placement_y_offsets.get(i["ch"], 0))) * i["scale"] + float(i.get("baseline_shift", 0))
                    for i in line["items"] + (marker_items if line_idx == 0 else [])
                    if i["kind"] == "glyph"
                ), default=0.0)
                # Large body text also needs room above its baseline.
                extra = max(0, table_bottom + 2 - baseline_y - top_ink)
                baseline_y += math.ceil(extra / grid_step) * grid_step
                table_bottom = None

            descender = max((
                ((i["glyph"].get("bbox") or i["glyph"].get("raw_bbox") or [0, 0, 0, 0])[3]
                 + float(placement_y_offsets.get(i["ch"], 0))) * i["scale"] + float(i.get("baseline_shift", 0))
                for i in line["items"] + (marker_items if line_idx == 0 else [])
                if i["kind"] == "glyph"
            ), default=0.0)
            above = max((i["above"] for i in line["items"] if i["kind"]=="inline"), default=0)
            below = max((i["below"] for i in line["items"] if i["kind"]=="inline"), default=0)
            if above:
                if not page()["strokes"] and baseline_y == margin_top:
                    baseline_y = max(baseline_y, grid_step+above)
                else:
                    baseline_y += max(0, above-grid_step*.65)
                    baseline_y = max(baseline_y, grid_step+above)
            if baseline_y + max(0.0, descender, below) > bottom_limit:
                source_point = {"line": paragraph_index, "offset": line["source_offset"]}
                new_page()
                baseline_y = max(baseline_y, grid_step+above)

            if list_info and not list_info.get("hide_marker") and line_idx == 0 and marker_items:
                _logical, marker_left, marker_right = _sequence_metrics(marker_items, float(letter_spacing))
                marker_visual_width = marker_right - marker_left
                marker_x = float(marker_center) - marker_visual_width / 2.0 - marker_left
                _place_glyph_sequence(
                    marker_items,
                    marker_x,
                    baseline_y,
                    page(),
                    placement_y_offsets,
                    float(letter_spacing),
                    jitter_x,
                    jitter_y,
                    rng,
                )

            _place_glyph_sequence(
                line["items"],
                line["start_x"],
                baseline_y,
                page(),
                placement_y_offsets,
                float(letter_spacing),
                jitter_x,
                jitter_y,
                rng,
            )

            baseline_y += max(grid_step*rows, below+grid_step) if below else grid_step*rows

        source_point = {"line": paragraph_index+1, "offset": 0}

    # A target beyond the text can be an existing image-only/blank page.
    finish_page()
    while pending_pdfs:
        if current_page["page_number"] >= max_pages:
            raise ValueError(f"El documento supera {max_pages} páginas; divídelo en notas más pequeñas.")
        current_page = _new_page(current_page["page_number"]+1)
        finish_page()

    composition = {
        "format": "hinote-composed-strokes-v5-rich",
        "text": document.get("plain_text", ""),
        "source_glyph_library": str(library_path),
        "layout": {
            "page_width": page_width,
            "page_height": page_height,
            "margin_left": margin_left,
            "margin_right": margin_right,
            "margin_top": margin_top,
            "margin_bottom": margin_bottom,
            "base_scale": base_scale,
            "line_grid_rows": line_grid_rows,
            "letter_spacing": letter_spacing,
            "word_spacing": word_spacing,
            "seed": seed,
            "jitter_x": jitter_x,
            "jitter_y": jitter_y,
            "snap_to_grid": snap_to_grid,
            "grid_step": grid_step,
            "wrap_tolerance": wrap_tolerance,
            "list_indent_squares": list_indent_squares,
            "auto_line_spacing": auto_line_spacing,
        },
        "page_count": current_page["page_number"],
        "pages": pages,
        "warnings": warnings,
    }
    if any(p.get("type") == "table" for p in paragraphs):
        from table_composer import GRID
        composition["layout"]["table_grid_step"] = GRID
    if page_sink is None and len(pages) == 1:
        composition["placements"] = pages[0]["placements"]
        composition["strokes"] = pages[0]["strokes"]
    return composition


def compose_text(
    library_path,
    text,
    *,
    seed=12345,
    page_width=1000.0,
    page_height=1600.0,
    margin_left=80.0,
    margin_right=80.0,
    margin_top=115.0,
    margin_bottom=55.0,
    scale=1.0,
    line_height=None,
    line_grid_rows=1,
    letter_spacing=0.0,
    word_spacing=26.0,
    jitter_x=0.12,
    jitter_y=0.0,
    snap_to_grid=True,
    grid_step=None,
    wrap_tolerance=5.0,
    list_indent_squares=1,
    auto_line_spacing=True,
):
    document = document_from_plain_text(text, scale=1.0)
    return compose_document(
        library_path,
        document,
        seed=seed,
        page_width=page_width,
        page_height=page_height,
        margin_left=margin_left,
        margin_right=margin_right,
        margin_top=margin_top,
        margin_bottom=margin_bottom,
        base_scale=scale,
        line_grid_rows=line_grid_rows,
        letter_spacing=letter_spacing,
        word_spacing=word_spacing,
        jitter_x=jitter_x,
        jitter_y=jitter_y,
        snap_to_grid=snap_to_grid,
        grid_step=grid_step,
        wrap_tolerance=wrap_tolerance,
        list_indent_squares=list_indent_squares,
        auto_line_spacing=auto_line_spacing,
    )


def save_composition(composition, output):
    Path(output).write_text(json.dumps(composition, ensure_ascii=False, indent=2), encoding="utf-8")
