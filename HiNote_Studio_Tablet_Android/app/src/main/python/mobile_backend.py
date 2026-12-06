"""Disk-backed, cancellable mobile pipeline; WebView never receives full geometry."""
from __future__ import annotations
import json
import gzip
import os
import math
import re
import shutil
import unicodedata
import uuid
from pathlib import Path
from handwriting_composer import compose_document
from mobile_hinote_writer import build_hinote_multi
from pencilengine_writer import write_pencilengine
from validate_hinote import validate_hinote
from pencilengine_width import width_level, native_width
import calibration
from table_composer import validate_table, cell_segments, border_stroke
from math_graph_composer import validate_object, object_text
MAX_CHARACTERS = 200_000
MAX_PAGES = 500
MAX_CACHE_BYTES = 512 * 1024 * 1024

def _number(value, low, high):
    number = float(value)
    if not math.isfinite(number):
        raise ValueError("Los ajustes deben contener números finitos.")
    return max(low, min(high, number))

def _settings(raw):
    s = json.loads(raw or "{}")
    return {"seed": int(_number(s.get("seed", 12345), 0, 2**31-1)),
        "letter_spacing": _number(s.get("letter_spacing", 0), -8, 8),
        "word_spacing": _number(s.get("word_spacing", 26), 12, 60),
        "line_grid_rows": int(_number(s.get("line_grid_rows", 1), 1, 4)),
        "list_indent_squares": int(_number(s.get("list_indent_squares", 1), 0, 6)),
        "wrap_tolerance": 5.0, "margin_bottom": 55.0,
        "auto_line_spacing": bool(s.get("auto_line_spacing", True))}

def _document(raw):
    if len(raw) > 4_000_000:
        raise ValueError("El documento tiene demasiado formato; divídelo en varias notas.")
    doc = json.loads(raw)
    paragraphs = doc.get("paragraphs", [])
    if not isinstance(paragraphs, list) or len(paragraphs) > 10_000:
        raise ValueError("El documento supera 10 000 párrafos.")
    chars = segments = cells = 0
    table_ids, object_ids = set(), set()
    def blocks_and_paragraphs():
        for para in paragraphs:
            yield para
            if para.get("type") in (None, "text"):
                for segment in para.get("segments", []):
                    if "table" in segment:
                        yield {"type":"table", "table":segment["table"]}
                    elif "object" in segment:
                        yield {"type":segment["object"]["kind"], "object":segment["object"]}

    for para in blocks_and_paragraphs():
        if para.get("type") == "pdf":
            pdf=para.get("pdf",{})
            if not re.fullmatch(r"[a-f0-9]{64}",str(pdf.get("asset",""))) or not isinstance(pdf.get("index"),int) or not 0<=pdf["index"]<500:
                raise ValueError("Página de PDF inválida")
            if "after_page" in pdf and (type(pdf["after_page"]) is not int or not 0<=pdf["after_page"]<499):
                raise ValueError("Posición de PDF inválida")
            if "blank_before" in pdf and (type(pdf["blank_before"]) is not int or not 0<=pdf["blank_before"]<499):
                raise ValueError("Separación de PDF inválida")
            current_segments=[]
        elif para.get("type") == "table":
            table = validate_table(para["table"])
            if table["id"] in table_ids: raise ValueError("Tabla duplicada en el documento")
            table_ids.add(table["id"])
            cells += len(table["rows"]) * len(table["widths"])
            if cells > 2000 or len(table_ids) > 50: raise ValueError("La nota admite hasta 50 tablas y 2000 celdas")
            current_segments = cell_segments(table)
        elif para.get("type") in ("formula", "graph"):
            obj = validate_object(para["object"], para["type"])
            if obj["id"] in object_ids: raise ValueError("Elemento matemático duplicado")
            object_ids.add(obj["id"])
            if len(object_ids) > 100: raise ValueError("La nota admite hasta 100 fórmulas y gráficas")
            chars += sum(len(text) for text in object_text(obj))
            current_segments = []
        elif para.get("type") not in (None, "text"):
            raise ValueError("Bloque de documento desconocido")
        else:
            current_segments = para.get("segments", [])
        for seg in current_segments:
            if not isinstance(seg.get("text", ""), str):
                raise ValueError("El texto de un segmento no es válido.")
            chars += len(seg.get("text", "")); segments += 1
            seg["scale"] = _number(seg.get("scale", 1), .35, 2)
            seg["opacity"] = _number(seg.get("opacity", 100), 1, 100)
            seg["thickness"] = width_level(seg.get("thickness", 0))
            if seg.get("script") not in (None, "normal", "sub", "sup"):
                raise ValueError("Posición de texto no válida.")
        for key in ("bold", "italic", "underline"):
            for seg in current_segments:
                if key in seg and not isinstance(seg[key], bool): raise ValueError("Formato de texto inválido")
        if para.get("list_exit"):
            e = para["list_exit"]
            e["indent"] = _number(e.get("indent",0),0,12)
            if e.get("stage") not in ("body","marker") or len(str(e.get("marker","")))>80: raise ValueError("Sangría de lista inválida")
            style=e.setdefault("style",{})
            style["scale"]=_number(style.get("scale",1),.35,2)
        if "indent_squares" in para:
            para["indent_squares"] = _number(para["indent_squares"], 0, 12)
        info = para.get("list")
        if info:
            info["level"] = int(_number(info.get("level", 0), 0, 8))
            if "indent_squares" in info:
                info["indent_squares"] = _number(info["indent_squares"], 0, 12)
            info["base_indent_squares"] = int(_number(info.get("base_indent_squares", 1), 0, 6))
            info["marker_scale"] = _number(info.get("marker_scale", 1), .35, 2)
            info["marker_opacity"] = _number(info.get("marker_opacity", 100), 1, 100)
            info["marker_thickness"] = width_level(info.get("marker_thickness", 0))
            if len(str(info.get("marker", ""))) > 80:
                raise ValueError("Marcador de lista demasiado largo.")
    if chars + max(0,len(paragraphs)-1) > MAX_CHARACTERS or segments > 20_000:
        raise ValueError("La nota supera 200 000 caracteres o 20 000 segmentos; divídela en varias notas.")
    return doc

def _check(token):
    if token is not None and token.isCancelled():
        raise InterruptedError("Operación cancelada")

def _json(obj):
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"), allow_nan=False)

def _snapshot(cache_dir, snapshot_id):
    if not re.fullmatch(r"[0-9a-f]{32}", snapshot_id):
        raise ValueError("Vista previa no válida. Actualiza la vista.")
    path = Path(cache_dir) / snapshot_id
    if not (path / "manifest.json").is_file():
        raise ValueError("La vista previa ya no está disponible. Actualízala.")
    return path

def compose(project_dir, cache_dir, document_json, settings_json, token=None, previous_snapshot=None):
    _check(token)
    doc, settings = _document(document_json), _settings(settings_json)
    project, cache = Path(project_dir), Path(cache_dir)
    profile_id = json.loads(settings_json or "{}").get("profile", "original")
    library, fallback, profile_revision = calibration.resolve(project, profile_id)
    inputs = {"version": 54, "paragraphs": doc["paragraphs"], "settings": settings,
              "page_insertions": [p["pdf"] for p in doc["paragraphs"] if p.get("type")=="pdf" and "after_page" in p["pdf"]],
              "profile": profile_id, "profile_revision": profile_revision}
    previous = old_info = resume = None
    checkpoints = []
    if previous_snapshot:
        try:
            previous = _snapshot(cache, previous_snapshot)
            old_inputs = json.loads((previous / "inputs.json").read_text(encoding="utf-8"))
            old_info = json.loads((previous / "manifest.json").read_text(encoding="utf-8"))
            if all(old_inputs.get(k) == inputs[k] for k in ("version", "settings", "profile", "profile_revision", "page_insertions")):
                common = 0
                for a, b in zip(old_inputs["paragraphs"], inputs["paragraphs"]):
                    if a != b: break
                    common += 1
                # A changed/inserted beside-object can change its preceding group.
                while common and inputs["paragraphs"][common-1].get("type") in ("formula", "graph"):
                    common -= 1
                entries = json.loads((previous / "checkpoints.json").read_text(encoding="utf-8"))
                eligible = [i for i in entries if i <= common and i < len(inputs["paragraphs"])]
                if eligible:
                    with gzip.open(previous / f"state-{max(eligible)}.json.gz", "rt", encoding="utf-8") as source:
                        resume = json.load(source)
                    checkpoints = [i for i in eligible if i <= resume["index"]]
        except (OSError, ValueError, KeyError, TypeError):
            resume = None; checkpoints = []
    snapshot_id = uuid.uuid4().hex
    work = cache / snapshot_id
    work.mkdir(parents=True)
    cache_bytes = 0
    stroke_counts = []
    table_pages = []
    object_pages = []
    pdf_pages = []
    page_ends = []
    try:
        def ready():
            if token is not None and hasattr(token, "onPageReady"):
                token.onPageReady(snapshot_id, _json({"snapshot": snapshot_id,
                    "page_count": len(stroke_counts), "table_pages": table_pages,
                    "object_pages": object_pages, "pdf_pages": pdf_pages}))
                _check(token)
        def copy_cached(name):
            nonlocal cache_bytes
            _check(token)
            source, target = previous / name, work / name
            try: os.link(source, target)
            except OSError: shutil.copyfile(source, target)
            cache_bytes += target.stat().st_size
        reused_pages = 0
        if resume:
            reused_pages = resume["page"]["page_number"] - 1
            for index in range(reused_pages):
                for suffix in ("bin", "json"):
                    copy_cached(f"page-{index}.{suffix}")
                cached_png = f"page-{index}-ink.png"
                if (previous / cached_png).is_file(): copy_cached(cached_png)
            stroke_counts.extend(old_info["stroke_counts"][:reused_pages])
            table_pages.extend(old_info["table_pages"][:reused_pages])
            object_pages.extend(old_info["object_pages"][:reused_pages])
            pdf_pages.extend(old_info.get("pdf_pages", [None]*reused_pages)[:reused_pages])
            page_ends.extend(old_info["page_ends"][:reused_pages])
            for i in checkpoints: copy_cached(f"state-{i}.json.gz")
            if reused_pages: ready()
        def save_checkpoint(state):
            nonlocal cache_bytes
            _check(token)
            index = state["index"]
            if index in checkpoints: return
            path = work / f"state-{index}.json.gz"
            with gzip.open(path, "wt", encoding="utf-8", compresslevel=1) as target:
                json.dump(state, target, ensure_ascii=False, separators=(",", ":"))
            cache_bytes += path.stat().st_size
            checkpoints.append(index)
            if cache_bytes > MAX_CACHE_BYTES: raise ValueError("La nota supera el espacio de trabajo de 512 MB")
        def sink(page):
            nonlocal cache_bytes
            _check(token)
            index = page["page_number"] - 1
            stroke_counts.append(len(page["strokes"]))
            table_pages.append(page.get("tables", []))
            object_pages.append(page.get("objects", []))
            pdf_pages.append(page.get("pdf"))
            page_ends.append(page["source_end"])
            if shutil.disk_usage(cache).free < 20 * 1024 * 1024:
                raise ValueError("No queda suficiente espacio para generar la nota.")
            binary = work / f"page-{index}.bin"
            write_pencilengine(page, project / "template_1stroke.hinote", binary)
            # Only the preview is rounded; the BIN keeps all original points.
            preview = {"strokes": [[s.get("color", "#000000"), s.get("opacity", 100),
                [[round(p["x"],3),round(p["y"],3),round(p["pressure"],4)] for p in s["points"]], native_width(s)]
                for s in page["strokes"]]}
            if page.get("pdf"): preview["pdf"]=page["pdf"]
            preview_path = work / f"page-{index}.json"
            preview_path.write_text(_json(preview), encoding="utf-8")
            cache_bytes += binary.stat().st_size + preview_path.stat().st_size
            if cache_bytes > MAX_CACHE_BYTES:
                raise ValueError("La nota supera el espacio de trabajo de 512 MB; divídela en varias notas.")
            if token is not None: token.onProgress(index + 1)
            ready()
        result = compose_document(project / "glyphs_v24.json", doc, **settings,
            page_sink=sink, check_cancelled=lambda: _check(token), max_pages=MAX_PAGES, library_data=library,
            resume_state=resume, checkpoint_sink=save_checkpoint if previous_snapshot is not None else None)
        used = set()
        for para in doc["paragraphs"]:
            if para.get("type") in ("formula", "graph"):
                for text in object_text(para["object"]): used.update(unicodedata.normalize("NFC", text))
            for seg in (cell_segments(para["table"]) if para.get("type") == "table" else para.get("segments", [])):
                if seg.get("object"):
                    texts = object_text(seg["object"])
                elif seg.get("table"):
                    texts = (s["text"] for s in cell_segments(seg["table"]))
                elif seg.get("imageAnchor"):
                    continue
                else:
                    texts = [seg["text"]]
                for text in texts:
                    used.update(unicodedata.normalize("NFC", text))
            used.update(str((para.get("list") or {}).get("marker", "")))
        restored = sorted(used & fallback)
        if restored: result["warnings"].insert(0, "Se usó la letra Original para: " + " ".join(restored))
        _check(token)
        manifest = {"snapshot": snapshot_id, "page_count": result["page_count"],
                    "layout": result["layout"], "warnings": result["warnings"],
                    "stroke_counts": stroke_counts}
        manifest["table_pages"] = table_pages
        manifest["object_pages"] = object_pages
        manifest["pdf_pages"] = pdf_pages
        manifest["page_ends"] = page_ends
        manifest["profile"] = profile_id
        manifest["profile_revision"] = profile_revision
        if previous_snapshot is not None:
            manifest["reused_pages"] = reused_pages
            (work / "inputs.json").write_text(_json(inputs), encoding="utf-8")
            (work / "checkpoints.json").write_text(_json(checkpoints), encoding="utf-8")
        (work / "manifest.json").write_text(_json(manifest), encoding="utf-8")
        return _json(manifest)
    except BaseException:
        shutil.rmtree(work, ignore_errors=True)
        raise

def snapshot_info(cache_dir, snapshot_id):
    return (_snapshot(cache_dir, snapshot_id)/"manifest.json").read_text(encoding="utf-8")

def page_preview(cache_dir, snapshot_id, index):
    work = _snapshot(cache_dir, snapshot_id)
    info = json.loads((work/"manifest.json").read_text(encoding="utf-8"))
    if not 0 <= index < info["page_count"]: raise ValueError("Página fuera de rango")
    return (work/f"page-{index}.json").read_text(encoding="utf-8")

def export_snapshot(project_dir, cache_dir, snapshot_id, title, grid, output_path, token=None,
                    images_json="[]", page_count=0, export_dir=None):
    work = _snapshot(cache_dir, snapshot_id)
    info = json.loads((work/"manifest.json").read_text(encoding="utf-8"))
    count = max(info["page_count"], int(page_count))
    if not 1 <= count <= MAX_PAGES:
        raise ValueError("El documento supera 500 páginas")
    rendered = Path(export_dir) if export_dir else work
    if export_dir and rendered.resolve().parent != Path(cache_dir).resolve():
        raise ValueError("Directorio de exportación inválido")
    images = _export_images(images_json, count, rendered)
    pdf_pages=[]
    for ref in info.get("pdf_pages",[]):
        if ref:
            asset=str(ref.get("asset",""))
            if not re.fullmatch(r"[a-f0-9]{64}",asset): raise ValueError("PDF inválido")
            path=Path(project_dir)/"pdfs-v50"/(asset+".pdf")
            if not path.is_file(): raise ValueError("Falta un PDF del documento")
            pdf_pages.append({**ref,"path":path})
        else: pdf_pages.append(None)
    pdf_pages += [None]*(count-len(pdf_pages))
    stroke_counts = info.get("stroke_counts", [1] * info["page_count"])
    bins = [work/f"page-{i}.bin" if i < info["page_count"] and stroke_counts[i] else None for i in range(count)]
    # `grid` is a preview-only preference, retained in the bridge signature.
    # Native page metadata is base3, so cached thumbnails must use that paper too.
    thumbs = [rendered/f"page-{i}-native.jpg" for i in range(count)]
    output = Path(output_path)
    try:
        _check(token)
        build_hinote_multi(Path(project_dir)/"template_1stroke.hinote", bins, output,
            title=title or "Nueva nota", thumbnails=thumbs, images=images, pdf_pages=pdf_pages, check_cancelled=lambda: _check(token))
        if not validate_hinote(output, check_cancelled=lambda: _check(token), quiet=True):
            raise RuntimeError("La nota generada no pasó la validación local")
        _check(token)
        return str(output)
    except BaseException:
        output.unlink(missing_ok=True)
        raise

def export_probe_page(project_dir, cache_dir, snapshot_id, index, title, output_path, token=None,
                      images_json="[]", page_count=0, export_dir=None):
    """Public transport experiment: one actual native page, never a fake lasso payload."""
    work = _snapshot(cache_dir, snapshot_id)
    info = json.loads((work / "manifest.json").read_text(encoding="utf-8"))
    count = max(info["page_count"], int(page_count))
    if not 1 <= count <= MAX_PAGES or not isinstance(index, int) or not 0 <= index < count:
        raise ValueError("Página de prueba fuera de rango")
    if not export_dir or Path(export_dir).resolve().parent != Path(cache_dir).resolve():
        raise ValueError("Directorio de exportación inválido")
    rendered = Path(export_dir)
    images = _export_images(images_json, 1, rendered)
    counts = info["stroke_counts"]
    binary = work / f"page-{index}.bin" if index < info["page_count"] and counts[index] else None
    output = Path(output_path)
    try:
        _check(token)
        build_hinote_multi(Path(project_dir) / "template_1stroke.hinote", [binary], output,
            title=title or "Prueba de una página", thumbnails=[rendered / "page-0-native.jpg"],
            images=images, check_cancelled=lambda: _check(token))
        if not validate_hinote(output, check_cancelled=lambda: _check(token), quiet=True):
            raise RuntimeError("La página de prueba no pasó la validación local")
        _check(token)
        return str(output)
    except BaseException:
        output.unlink(missing_ok=True)
        raise

def export_transfer_sample(project_dir, cache_dir, preview_json, output_path, export_dir, token=None):
    """Three genuine native strokes, from the exact preview used by the Android test."""
    if Path(export_dir).resolve().parent != Path(cache_dir).resolve():
        raise ValueError("Directorio de exportación inválido")
    records = json.loads(preview_json)["strokes"]
    if len(records) != 3:
        raise ValueError("La muestra requiere tres trazos")
    strokes = []
    for color, opacity, points, width in records:
        if len(points) != 2 or not re.fullmatch(r"#[0-9a-fA-F]{6}", color):
            raise ValueError("Muestra no válida")
        coords = [(float(p[0]), float(p[1])) for p in points]
        if any(not math.isfinite(x+y) or not 0 <= x <= 1000 or not 0 <= y <= 1600 for x, y in coords):
            raise ValueError("Coordenadas de muestra inválidas")
        strokes.append(border_stroke(coords, {"color": color, "border": _number(width, .1, 10)}))
    output, rendered = Path(output_path), Path(export_dir)
    try:
        _check(token)
        binary = rendered / "sample.bin"
        write_pencilengine({"strokes": strokes}, Path(project_dir)/"template_1stroke.hinote", binary)
        build_hinote_multi(Path(project_dir)/"template_1stroke.hinote", [binary], output,
            title="HiNote · Temporal de tres rayas", thumbnails=[rendered/"page-0-native.jpg"],
            check_cancelled=lambda: _check(token))
        if not validate_hinote(output, check_cancelled=lambda: _check(token), quiet=True):
            raise RuntimeError("La muestra no pasó la validación")
        _check(token)
        return str(output)
    except BaseException:
        output.unlink(missing_ok=True)
        raise

def _export_images(raw, count, directory):
    """Only native-prepared image files inside this isolated export are trusted."""
    records = json.loads(raw)
    if not isinstance(records, list) or len(records) > 200:
        raise ValueError("La nota admite hasta 200 imágenes")
    pages = [[] for _ in range(count)]
    ids = set()
    for item in records:
        page = item.get("page")
        if not isinstance(page, int) or not 0 <= page < count:
            raise ValueError("Página de imagen inválida")
        identity = item.get("id", "")
        if not re.fullmatch(r"[a-zA-Z0-9_-]{1,80}", identity) or identity in ids:
            raise ValueError("Identificador de imagen inválido o repetido")
        ids.add(identity)
        source = Path(item["path"]).resolve()
        if not source.is_relative_to(directory.resolve()) or not source.is_file() or source.suffix not in (".jpg", ".png"):
            raise ValueError("Archivo de imagen inválido")
        clean = {"path": str(source)}
        for key, low, high in (("x",-3200,3200),("y",-3200,3200),("width",1,3200),("height",1,3200),("angle",-360,360)):
            value = float(item[key])
            if not math.isfinite(value) or not low <= value <= high:
                raise ValueError("Transformación de imagen inválida")
            clean[key] = value
        pages[page].append(clean)
        if len(pages[page]) > 20:
            raise ValueError("Cada página admite hasta 20 imágenes")
    return pages

def remove_snapshot(cache_dir, snapshot_id):
    if re.fullmatch(r"[0-9a-f]{32}", snapshot_id):
        shutil.rmtree(Path(cache_dir)/snapshot_id, ignore_errors=True)
