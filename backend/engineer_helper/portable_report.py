"""Embed the checked source sheet and route data in a portable review page."""

import base64
import json
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

from .pdf_input import RENDER_SIDE, render_pdf

VIEWER = """
<style>
.sheet-dialog { width:min(920px,92vw); border:1px solid #aacbc6; border-radius:12px }
.sheet-dialog::backdrop { background:#0a2b2899 }
.sheet-dialog canvas { width:100%; display:block }
.sheet-dialog header, .sheet-refs { display:flex; flex-wrap:wrap; gap:.45em; align-items:center }
.sheet-dialog header strong { flex:1 }
button { padding:.45em .7em; color:#07534c; border:1px solid #97c0b9; background:#fff;
  border-radius:6px; cursor:pointer; font:inherit }
button:hover, button:focus-visible { background:#dceee9 }
@media print { button, .sheet-dialog { display:none } }
</style>
<script>
document.addEventListener("DOMContentLoaded", () => {
  for (const archive of document.querySelectorAll(".route-archive")) {
    const data = archive.querySelector("script");
    const route = JSON.parse(data.textContent);
    const dialog = archive.querySelector("dialog");
    const sheet = archive.querySelector("img");
    const canvas = dialog.querySelector("canvas");
    function reveal(id) {
      const field = route.evidence[id];
      const [x, y, right, bottom] = field.box;
      const drawing = canvas.getContext("2d");
      const size = Math.max(960, 3 * (right - x), 5 * (bottom - y));
      canvas.width = size;
      canvas.height = size * .62;
      const left = Math.max(0, Math.min(sheet.naturalWidth - size, (x + right - size) / 2));
      const top = Math.max(0, Math.min(sheet.naturalHeight - canvas.height, (y + bottom - canvas.height) / 2));
      drawing.drawImage(sheet, -left, -top);
      drawing.lineWidth = 3;
      drawing.strokeStyle = "#c55b13";
      drawing.strokeRect(x - left - 6, y - top - 6, right - x + 12, bottom - y + 12);
      dialog.querySelector("strong").textContent = id + " · " + field.label;
      if (!dialog.open) dialog.showModal();
    }
    dialog.querySelector("button").onclick = () => dialog.close();
    archive.querySelector(".download").onclick = () => {
      const file = new Blob([data.textContent], {type:"application/json"});
      const link = document.createElement("a");
      link.href = URL.createObjectURL(file);
      link.download = "route.json";
      link.click();
      setTimeout(() => URL.revokeObjectURL(link.href), 2000);
    };
    if (!sheet) continue;
    archive.addEventListener("drawing", async event => {
      await sheet.decode();
      reveal(event.detail);
    });
    const refs = archive.querySelector(".sheet-refs");
    for (const [id, field] of Object.entries(route.evidence)) {
      if (!Array.isArray(field.box) || field.box.length !== 4 || !field.box.every(Number.isFinite)) continue;
      const button = document.createElement("button");
      button.textContent = field.label;
      button.onclick = async () => { await sheet.decode(); reveal(id); };
      refs.append(button);
    }
  }
});
</script>
"""


def sheet_data(trial):
    source = trial["draft"].get("source", {})
    if source.get("format") != "pdf" or source.get("max_side") != RENDER_SIDE:
        return ""
    filename = Path(trial["meta"]["drawing"]).name
    path = Path(trial["path"]).parent / "sources" / filename
    data = path.read_bytes()
    if sha256(data).hexdigest() != source.get("sha256"):
        raise ValueError("Исходный PDF не совпадает с версией маршрута")
    with TemporaryDirectory() as directory:
        target = Path(directory) / "sheet.png"
        render_pdf(data, target, page=source["page"])
        return base64.b64encode(target.read_bytes()).decode("ascii")


def engineer_page(trial):
    viewer = (
        Path(__file__)
        .with_name("engineer_view.js")
        .read_text(encoding="utf-8")
    )
    return (
        VIEWER
        + "<main></main>"
        + portable_archive(trial)
        + '<script type="module">'
        + viewer
        + """
const archive = document.querySelector(".route-archive");
const draft = JSON.parse(archive.querySelector("script").textContent);
function openDrawing(id) {
  archive.dispatchEvent(new CustomEvent("drawing", { detail: id }));
}
const open = archive.querySelector("img") ? openDrawing : null;
document.querySelector("main").append(engineerView(draft, open));
</script>
"""
    )


def portable_archive(trial):
    """No absolute paths or API calls are needed for the embedded evidence."""
    serialized = json.dumps(
        trial["draft"], ensure_ascii=False, allow_nan=False
    )
    serialized = serialized.replace("<", "\\u003c")
    drawing = ""
    if encoded := sheet_data(trial):
        drawing = (
            "<details><summary>Открыть выноски на чертеже</summary>"
            "<p>Выберите обозначение для просмотра его места на листе.</p>"
            '<div class="sheet-refs"></div></details>'
            f'<img hidden alt="" src="data:image/png;base64,{encoded}">'
        )
    return (
        '<section class="route-archive">'
        f'<script type="application/json">{serialized}</script>'
        '<button class="download">Скачать JSON маршрута</button>'
        '<dialog class="sheet-dialog"><header><strong></strong>'
        "<button>Закрыть</button></header><canvas></canvas></dialog>"
        f"{drawing}</section>"
    )
