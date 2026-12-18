"""Compose and check image-only PDFs against the actual selected frames, in order."""
from io import BytesIO
from pathlib import Path
import sys

import pymupdf
from PIL import Image


def page_image(path):
    """Preserve opaque JPEG/PNG bytes. Normalize WebP/transparency losslessly on PDF white."""
    data = Path(path).read_bytes()
    with Image.open(BytesIO(data)) as image:
        if image.format in {"JPEG", "PNG"} and not image.has_transparency_data:
            return data
        rgba = image.convert("RGBA")
        opaque = Image.new("RGB", rgba.size, "white")
        opaque.paste(rgba, mask=rgba.getchannel("A"))
        output = BytesIO()
        opaque.save(output, format="PNG")
        return output.getvalue()


def verify_pages(pdf_path, sources):
    with pymupdf.open(pdf_path) as pdf:
        if len(pdf) != len(sources):
            raise ValueError("PDF/kept page counts differ")
        for page, source in zip(pdf, sources):
            pix = pymupdf.Pixmap(page_image(source))
            images = page.get_image_info(hashes=True)
            if len(images) == 1:
                img = images[0]
                expected = (pix.width, pix.height, pix.digest)
                actual = (img["width"], img["height"], img["digest"])
                page_box = tuple(page.rect)
                a, b, c, d, _, _ = img["transform"]
                upright = a > 0 and d > 0 and abs(b) < 0.01 and abs(c) < 0.01 and page.rotation == 0
                full_page = all(abs(x-y) < 0.25 for x, y in zip(img["bbox"], page_box))
                undistorted = abs(a / d - pix.width / pix.height) < 0.001 if upright else False
                if (actual == expected and full_page and undistorted
                        and [kind for kind, _ in page.get_bboxlog()] == ["fill-image"]):
                    continue
            raise ValueError(f"PDF page {page.number+1} does not show its selected frame: {source.name}")


def compose_pdf(path, sources):
    if path.exists():
        verify_pages(path, sources)  # idempotent, but never overwrite a conflicting PDF
        return
    with pymupdf.open() as pdf:
        for source in sources:
            data = page_image(source)
            with Image.open(BytesIO(data)) as image:
                page = pdf.new_page(width=image.width, height=image.height)
            page.insert_image(page.rect, stream=data)
        payload = pdf.tobytes(deflate=True)
    with path.open("xb") as out:
        out.write(payload)


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
