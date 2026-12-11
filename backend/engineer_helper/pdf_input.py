import shutil
import subprocess
from hashlib import sha256

PDF_TYPE = "application/pdf"
RENDER_SIDE = 4800


def render_pdf(data, target, *, page=1):
    executable = shutil.which("pdftoppm")
    if not executable:
        raise ValueError(
            "Для PDF установите Poppler и добавьте pdftoppm в PATH."
        )
    if not data.startswith(b"%PDF-"):
        raise ValueError("Файл не открывается как PDF.")
    source = target.with_suffix(".pdf")
    source.write_bytes(data)
    command = [
        executable,
        "-f",
        str(page),
        "-l",
        str(page),
        "-singlefile",
        "-scale-to",
        str(RENDER_SIDE),
        "-png",
        str(source),
        str(target.with_suffix("")),
    ]
    try:
        subprocess.run(
            command,
            check=True,
            timeout=30,
            capture_output=True,
        )
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as error:
        raise ValueError(f"Не удалось открыть страницу {page} PDF.") from error
    if not target.is_file():
        raise ValueError(f"Страница {page} отсутствует в PDF.")
    return {
        "format": "pdf",
        "page": page,
        "sha256": sha256(data).hexdigest(),
        "renderer": "pdftoppm",
        "max_side": RENDER_SIDE,
    }
