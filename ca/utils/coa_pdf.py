from __future__ import annotations

import json
import math
import os
from collections import deque
from io import BytesIO
from typing import Any

import qrcode
from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageFont
from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER, TA_LEFT, TA_RIGHT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.utils import ImageReader
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas
from reportlab.platypus import Paragraph


PAGE_WIDTH, PAGE_HEIGHT = A4

NAVY = colors.HexColor("#234B97")
INDIGO = colors.HexColor("#3157A4")
CYAN = colors.HexColor("#138FD0")
CYAN_GLOW = colors.HexColor("#56A9DC")
CYAN_DARK = colors.HexColor("#0879B8")
GOLD = colors.HexColor("#F2A900")
GOLD_LIGHT = colors.HexColor("#FFF8E5")
GOLD_BORDER = colors.HexColor("#E7C65E")
BLUE = colors.HexColor("#174FB5")
GREEN = colors.HexColor("#32964B")
GREEN_BG = colors.HexColor("#EDF7EF")
RED = colors.HexColor("#B91C1C")
RED_BG = colors.HexColor("#FEF2F2")
AMBER = colors.HexColor("#9A5B00")
AMBER_BG = colors.HexColor("#FFF5E5")
SLATE = colors.HexColor("#27384C")
MUTED = colors.HexColor("#5F6F7F")
LIGHT = colors.HexColor("#F7F9FB")
LIGHT_BLUE = colors.HexColor("#EFF6FB")
CELESTIAL_BG = colors.white
TEAL_SOFT = colors.HexColor("#EFF7F0")
BORDER = colors.HexColor("#D4DEE7")
WHITE = colors.white


def _register_fonts() -> tuple[str, str, str, str]:
    regular = "Helvetica"
    bold = "Helvetica-Bold"
    italic = "Helvetica-Oblique"
    mono = "Courier"

    candidates = (
        (
            "DejaVu",
            "DejaVuSans.ttf",
            "DejaVuBold",
            "DejaVuSans-Bold.ttf",
            "DejaVuOblique",
            "DejaVuSans-Oblique.ttf",
            "DejaVuMono",
            "DejaVuSansMono.ttf",
        ),
        (
            "DejaVu",
            "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
            "DejaVuBold",
            "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
            "DejaVuOblique",
            "/usr/share/fonts/truetype/dejavu/DejaVuSans-Oblique.ttf",
            "DejaVuMono",
            "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf",
        ),
    )

    for (
        regular_name,
        regular_file,
        bold_name,
        bold_file,
        italic_name,
        italic_file,
        mono_name,
        mono_file,
    ) in candidates:
        try:
            pdfmetrics.registerFont(
                TTFont(regular_name, regular_file)
            )
            pdfmetrics.registerFont(
                TTFont(bold_name, bold_file)
            )

            try:
                pdfmetrics.registerFont(
                    TTFont(italic_name, italic_file)
                )
                italic = italic_name
            except Exception:
                pass

            try:
                pdfmetrics.registerFont(
                    TTFont(mono_name, mono_file)
                )
                mono = mono_name
            except Exception:
                pass

            regular = regular_name
            bold = bold_name
            break
        except Exception:
            continue

    return regular, bold, italic, mono


BODY_FONT, BOLD_FONT, ITALIC_FONT, MONO_FONT = _register_fonts()


def _safe(value: Any, default: str = "—") -> str:
    if value is None:
        return default

    value = str(value).strip()

    return value if value else default


def _date(value: Any) -> str:
    if not value:
        return "—"

    try:
        return value.strftime("%d %b %Y")
    except Exception:
        return str(value)


def _datetime(value: Any) -> str:
    if not value:
        return "—"

    try:
        return value.strftime("%d %b %Y %H:%M")
    except Exception:
        return str(value)


def _number(value: Any, decimals: int = 4) -> str:
    if value is None:
        return "—"

    try:
        number = float(value)

        if not math.isfinite(number):
            return "—"

        result = f"{number:.{decimals}f}".rstrip("0").rstrip(".")

        return result or "0"
    except (TypeError, ValueError):
        return str(value)


def _choice_display(
    obj: Any,
    field: str,
) -> str:
    display_method = getattr(
        obj,
        f"get_{field}_display",
        None,
    )

    if callable(display_method):
        try:
            return _safe(display_method())
        except Exception:
            pass

    return _safe(
        getattr(obj, field, None)
    )


def _status_text(status: str | None) -> str:
    return {
        "PASS": "PASS",
        "FAIL": "FAIL",
        "NA": "N/A",
        "NOT_RATED": "NOT RATED",
    }.get(status, "PENDING")


def _status_colors(status: str | None):
    if status == "PASS":
        return GREEN_BG, GREEN

    if status == "FAIL":
        return RED_BG, RED

    if status == "NA":
        return LIGHT, MUTED

    if status == "NOT_RATED":
        return AMBER_BG, AMBER

    return AMBER_BG, AMBER


def _method_name(method: Any) -> str:
    if not method:
        return "—"

    for attr in (
        "name",
        "method_name",
        "title",
        "code",
        "reference",
    ):
        value = getattr(method, attr, None)

        if value:
            return str(value)

    return str(method)


def _specification_text(parameter: Any) -> str:
    if parameter is None:
        return "Not specified"

    minimum = getattr(
        parameter,
        "min_limit",
        None,
    )
    maximum = getattr(
        parameter,
        "max_limit",
        None,
    )

    if minimum is not None and maximum is not None:
        return (
            f"{_number(minimum)} – "
            f"{_number(maximum)}"
        )

    if minimum is not None:
        return f"≥ {_number(minimum)}"

    if maximum is not None:
        return f"≤ {_number(maximum)}"

    return "Not specified"


def _serialize_verification_payload(coa: Any) -> str:
    getter = getattr(
        coa,
        "get_verification_payload",
        None,
    )

    if not callable(getter):
        return ""

    payload = getter()

    if isinstance(payload, str):
        return payload

    return json.dumps(
        payload,
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    )


def generate_qr_code(
    data: Any,
    box_size: int = 8,
    border: int = 2,
) -> BytesIO:
    if not isinstance(data, str):
        data = json.dumps(
            data,
            sort_keys=True,
            separators=(",", ":"),
            default=str,
        )

    qr = qrcode.QRCode(
        version=None,
        error_correction=qrcode.constants.ERROR_CORRECT_H,
        box_size=box_size,
        border=border,
    )

    qr.add_data(data)
    qr.make(fit=True)

    image = qr.make_image(
        fill_color="black",
        back_color="white",
    ).convert("RGBA")

    buffer = BytesIO()

    image.save(
        buffer,
        format="PNG",
        optimize=True,
    )

    buffer.seek(0)

    return buffer


def _load_font(
    size: int,
    bold: bool = False,
):
    candidates = (
        "DejaVuSans-Bold.ttf"
        if bold
        else "DejaVuSans.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"
        if bold
        else "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/usr/share/fonts/dejavu/DejaVuSans-Bold.ttf"
        if bold
        else "/usr/share/fonts/dejavu/DejaVuSans.ttf",
    )

    for path in candidates:
        try:
            return ImageFont.truetype(
                path,
                size,
            )
        except Exception:
            continue

    return ImageFont.load_default()


def create_celestial_watermark(
    text: str = "CONTROLLED LABORATORY DOCUMENT",
    font_size: int = 72,
    opacity: int = 24,
) -> Image.Image:
    size = 1100

    image = Image.new(
        "RGBA",
        (size, size),
        (0, 0, 0, 0),
    )

    draw = ImageDraw.Draw(image)

    font = _load_font(
        font_size,
        bold=True,
    )

    try:
        bbox = draw.textbbox(
            (0, 0),
            text,
            font=font,
        )

        text_width = bbox[2] - bbox[0]
        text_height = bbox[3] - bbox[1]
    except Exception:
        text_width, text_height = draw.textsize(
            text,
            font=font,
        )

    x = (size - text_width) / 2
    y = (size - text_height) / 2

    draw.text(
        (x + 4, y + 4),
        text,
        fill=(
            0,
            35,
            80,
            max(5, opacity // 2),
        ),
        font=font,
    )

    draw.text(
        (x, y),
        text,
        fill=(
            0,
            155,
            210,
            opacity,
        ),
        font=font,
    )

    draw.rectangle(
        (
            100,
            100,
            size - 100,
            size - 100,
        ),
        outline=(
            0,
            184,
            217,
            max(5, opacity // 2),
        ),
        width=3,
    )

    return image.rotate(
        35,
        expand=True,
        resample=Image.Resampling.BICUBIC,
    )


def _bytes_to_png_reader(raw_bytes: bytes) -> ImageReader | None:
    if not raw_bytes:
        return None
    try:
        with Image.open(BytesIO(raw_bytes)) as img:
            converted = img.convert("RGBA")
            png_buf = BytesIO()
            converted.save(png_buf, format="PNG")
            png_buf.seek(0)
            return ImageReader(png_buf)
    except Exception:
        try:
            return ImageReader(BytesIO(raw_bytes))
        except Exception:
            return None


def _image_to_reader(
    image: Any,
) -> ImageReader | None:
    if image is None:
        return None

    try:
        if isinstance(image, BytesIO):
            image.seek(0)
            return _bytes_to_png_reader(image.getvalue())

        if isinstance(image, (bytes, bytearray)):
            return _bytes_to_png_reader(bytes(image))

        if isinstance(image, Image.Image):
            buffer = BytesIO()
            image.convert("RGBA").save(buffer, format="PNG")
            buffer.seek(0)
            return ImageReader(buffer)

        if hasattr(image, "open") and getattr(image, "name", ""):
            try:
                with image.open("rb") as fh:
                    return _bytes_to_png_reader(fh.read())
            except Exception:
                pass

        if hasattr(image, "read"):
            try:
                image.seek(0)
            except Exception:
                pass
            return _bytes_to_png_reader(image.read())

        path = getattr(image, "path", None)
        if path and os.path.exists(path):
            with open(path, "rb") as fh:
                return _bytes_to_png_reader(fh.read())

        if isinstance(image, str) and os.path.exists(image):
            with open(image, "rb") as fh:
                return _bytes_to_png_reader(fh.read())

    except Exception:
        return None

    return None


def create_logo_watermark(logo, opacity: float = 0.30) -> Image.Image | None:
    """Return a softly faded, transparent watermark derived from the company logo."""
    if not logo:
        return None

    try:
        with logo.open("rb") as source:
            image = Image.open(source).convert("RGBA")
        image.thumbnail((1800, 1400), Image.Resampling.LANCZOS)

        pixels = image.load()
        for y in range(image.height):
            for x in range(image.width):
                red, green, blue, alpha = pixels[x, y]
                if min(red, green, blue) > 242 and max(red, green, blue) - min(red, green, blue) < 18:
                    alpha = 0
                else:
                    alpha = round(alpha * opacity)
                pixels[x, y] = (red, green, blue, alpha)
        return image
    except Exception:
        return None


def _company_header_logo_reader(logo) -> ImageReader | None:
    """Prepare a crisp, color-rich company mark with its pale canvas feathered away."""
    if not logo:
        return None
    try:
        with logo.open("rb") as source:
            image = Image.open(source).convert("RGBA")
        image.thumbnail((1000, 1000), Image.Resampling.LANCZOS)
        alpha_channel = image.getchannel("A")
        rgb = Image.merge("RGB", image.split()[:3])
        rgb = ImageEnhance.Color(rgb).enhance(1.14)
        rgb = ImageEnhance.Contrast(rgb).enhance(1.08)
        image = rgb.convert("RGBA")
        image.putalpha(alpha_channel)

        pixels = image.load()
        width, height = image.size
        background = bytearray(width * height)
        queue = deque()

        def is_light_neutral(x, y):
            red, green, blue, alpha = pixels[x, y]
            return alpha > 0 and min(red, green, blue) >= 212 and max(red, green, blue) - min(red, green, blue) <= 42

        for x in range(width):
            for y in (0, height - 1):
                index = y * width + x
                if not background[index] and is_light_neutral(x, y):
                    background[index] = 1
                    queue.append((x, y))
        for y in range(1, height - 1):
            for x in (0, width - 1):
                index = y * width + x
                if not background[index] and is_light_neutral(x, y):
                    background[index] = 1
                    queue.append((x, y))

        while queue:
            x, y = queue.popleft()
            for next_x, next_y in ((x - 1, y), (x + 1, y), (x, y - 1), (x, y + 1)):
                if not (0 <= next_x < width and 0 <= next_y < height):
                    continue
                index = next_y * width + next_x
                if background[index] or not is_light_neutral(next_x, next_y):
                    continue
                background[index] = 1
                queue.append((next_x, next_y))

        for y in range(height):
            for x in range(width):
                index = y * width + x
                if not background[index]:
                    continue
                red, green, blue, alpha = pixels[x, y]
                luminance = (red * 299 + green * 587 + blue * 114) / 1000
                # Ease the matte down over the last pale edge pixels instead
                # of leaving a hard white square or a sharp cut-out border.
                keep_alpha = max(0.0, min(1.0, (248 - luminance) / 34))
                pixels[x, y] = (red, green, blue, round(alpha * keep_alpha))

        return _image_to_reader(image)
    except Exception:
        return _image_to_reader(logo)


_CERTIFICATE_BACKGROUND: bytes | None = None
_CERTIFICATE_HEADER_BACKGROUND: bytes | None = None


def _certificate_brand_background() -> ImageReader:
    """Create a print-friendly wash of the company green, blue, cyan, and gold."""
    global _CERTIFICATE_BACKGROUND
    if _CERTIFICATE_BACKGROUND is None:
        width, height = 1240, 1754
        background = Image.new("RGBA", (width, height), (255, 255, 255, 255))
        ribbons = Image.new("RGBA", (width, height), (0, 0, 0, 0))
        draw = ImageDraw.Draw(ribbons)
        palette = ((50, 150, 75), (19, 143, 208), (242, 169, 0), (35, 75, 151))

        def gradient_color(progress: float) -> tuple[int, int, int]:
            position = (progress % 1.0) * len(palette)
            index = int(position)
            fraction = position - index
            first = palette[index]
            second = palette[(index + 1) % len(palette)]
            return tuple(round(a + (b - a) * fraction) for a, b in zip(first, second))

        # Broad translucent bands spiral out from the center and continue past
        # the page edges, so the artwork reads as a continuous brand gradient.
        for offset, turns, alpha, line_width in ((0.0, 2.7, 24, 104), (0.54, 2.35, 15, 58)):
            points = []
            steps = 420
            for step in range(steps + 1):
                progress = step / steps
                angle = progress * turns * math.tau + offset
                radius = 22 + progress * math.hypot(width, height) * 0.56
                x = width * 0.5 + math.cos(angle) * radius
                y = height * 0.49 + math.sin(angle) * radius * 0.88
                points.append((x, y))
            for step, (start, end) in enumerate(zip(points, points[1:])):
                draw.line((start, end), fill=(*gradient_color(step / steps), alpha), width=line_width, joint="curve")

        ribbons = ribbons.filter(ImageFilter.GaussianBlur(56))
        background = Image.alpha_composite(background, ribbons)
        buffer = BytesIO()
        background.convert("RGB").save(buffer, format="JPEG", quality=91, optimize=True)
        _CERTIFICATE_BACKGROUND = buffer.getvalue()

    return ImageReader(BytesIO(_CERTIFICATE_BACKGROUND))


def _certificate_header_background() -> ImageReader:
    """Create a brighter brand aurora with a seamless luminous field behind the logo."""
    global _CERTIFICATE_HEADER_BACKGROUND
    if _CERTIFICATE_HEADER_BACKGROUND is None:
        width, height = 1680, 300
        base = Image.new("RGBA", (width, height), (5, 17, 39, 255))
        draw = ImageDraw.Draw(base)
        gradient_stops = (
            (0.0, (8, 34, 72)),
            (0.28, (12, 68, 112)),
            (0.57, (13, 99, 126)),
            (0.78, (24, 77, 139)),
            (1.0, (12, 41, 88)),
        )
        for x in range(width):
            progress = x / max(1, width - 1)
            for stop_index in range(len(gradient_stops) - 1):
                start, first = gradient_stops[stop_index]
                end, second = gradient_stops[stop_index + 1]
                if start <= progress <= end:
                    blend = (progress - start) / (end - start)
                    color = tuple(round(a + (b - a) * blend) for a, b in zip(first, second))
                    break
            draw.line((x, 0, x, height), fill=(*color, 255))

        center_x, center_y = round(width * 0.79), round(height * 0.55)
        glow = Image.new("RGBA", (width, height), (0, 0, 0, 0))
        glow_draw = ImageDraw.Draw(glow)
        glow_draw.ellipse(
            (center_x - 470, center_y - 260, center_x + 470, center_y + 260),
            fill=(28, 145, 188, 52),
        )
        glow_draw.ellipse(
            (center_x - 300, center_y - 185, center_x + 300, center_y + 185),
            fill=(48, 95, 183, 42),
        )
        base = Image.alpha_composite(base, glow.filter(ImageFilter.GaussianBlur(92)))

        # Build a broad, multi-tone radial field around the company mark. The
        # large blurred ellipses blend into the brighter header without adding
        # a box behind the logo; its pale canvas is feathered separately.
        logo_aurora = Image.new("RGBA", (width, height), (0, 0, 0, 0))
        aurora_draw = ImageDraw.Draw(logo_aurora)
        aurora_draw.ellipse(
            (-170, -180, 530, 480),
            fill=(30, 166, 207, 92),
        )
        aurora_draw.ellipse(
            (0, -16, 360, 316),
            fill=(32, 137, 223, 112),
        )
        aurora_draw.ellipse(
            (28, 6, 332, 294),
            fill=(40, 195, 208, 104),
        )
        aurora_draw.ellipse(
            (63, 32, 297, 268),
            fill=(117, 220, 229, 66),
        )
        warm_edge = Image.new("RGBA", (width, height), (0, 0, 0, 0))
        ImageDraw.Draw(warm_edge).ellipse(
            (68, 75, 285, 304),
            fill=(239, 179, 53, 35),
        )
        logo_aurora = Image.alpha_composite(
            logo_aurora,
            warm_edge.filter(ImageFilter.GaussianBlur(47)),
        )
        base = Image.alpha_composite(base, logo_aurora.filter(ImageFilter.GaussianBlur(54)))

        # A fine illuminated orbit distinguishes the logo while its feathered
        # edge keeps the glow flowing into the surrounding color field.
        logo_orbits = Image.new("RGBA", (width, height), (0, 0, 0, 0))
        orbit_draw = ImageDraw.Draw(logo_orbits)
        for bounds, color, stroke_width in (
            ((24, 8, 316, 292), (119, 238, 245, 112), 3),
            ((43, 25, 297, 275), (112, 178, 255, 78), 2),
            ((64, 43, 276, 257), (170, 245, 225, 62), 1),
        ):
            orbit_draw.ellipse(bounds, outline=color, width=stroke_width)
        base = Image.alpha_composite(base, logo_orbits.filter(ImageFilter.GaussianBlur(2.8)))

        star_field = Image.new("RGBA", (width, height), (0, 0, 0, 0))
        star_draw = ImageDraw.Draw(star_field)
        for x, y, radius, alpha, color in (
            (355, 42, 1.2, 44, (135, 235, 245)),
            (420, 238, 1.0, 36, (132, 169, 255)),
            (820, 39, 1.3, 38, (105, 221, 224)),
            (965, 258, 1.1, 34, (156, 187, 255)),
            (1250, 43, 1.3, 42, (132, 223, 236)),
            (1500, 252, 1.1, 36, (124, 174, 255)),
            (1620, 74, 1.0, 32, (125, 223, 220)),
        ):
            star_draw.ellipse((x - radius, y - radius, x + radius, y + radius), fill=(*color, alpha))
        base = Image.alpha_composite(base, star_field.filter(ImageFilter.GaussianBlur(0.6)))

        # A restrained oval spiral carries the halo into the existing ribbons
        # and makes the transition feel continuous across the certificate top.
        logo_spiral = Image.new("RGBA", (width, height), (0, 0, 0, 0))
        logo_spiral_draw = ImageDraw.Draw(logo_spiral)
        spiral_points = []
        for step in range(321):
            progress = step / 320
            angle = progress * math.tau * 1.28 - 0.35
            radius = 22 + progress * 145
            spiral_points.append((
                170 + math.cos(angle) * radius,
                150 + math.sin(angle) * radius * 0.7,
            ))
        for step, (start, end) in enumerate(zip(spiral_points, spiral_points[1:])):
            progress = step / max(1, len(spiral_points) - 1)
            color = (77, 215, 224) if progress < 0.55 else (99, 155, 241)
            logo_spiral_draw.line((start, end), fill=(*color, 28), width=7, joint="curve")
        base = Image.alpha_composite(base, logo_spiral.filter(ImageFilter.GaussianBlur(12)))

        ribbons = Image.new("RGBA", (width, height), (0, 0, 0, 0))
        ribbon_draw = ImageDraw.Draw(ribbons)
        palette = ((49, 202, 214), (68, 142, 246), (105, 126, 231), (43, 190, 158))

        def ribbon_color(progress: float) -> tuple[int, int, int]:
            position = (progress % 1.0) * len(palette)
            index = int(position)
            blend = position - index
            first, second = palette[index], palette[(index + 1) % len(palette)]
            return tuple(round(a + (b - a) * blend) for a, b in zip(first, second))

        for offset, turns, alpha, line_width in ((0.1, 1.45, 78, 88), (2.25, 1.55, 58, 46), (4.35, 1.35, 48, 17)):
            points = []
            steps = 460
            for step in range(steps + 1):
                progress = step / steps
                angle = progress * turns * math.tau + offset
                radius = 18 + progress * 930
                points.append((
                    center_x + math.cos(angle) * radius,
                    center_y + math.sin(angle) * radius * 0.48,
                ))
            for step, (start, end) in enumerate(zip(points, points[1:])):
                ribbon_draw.line(
                    (start, end),
                    fill=(*ribbon_color(step / steps), alpha),
                    width=line_width,
                    joint="curve",
                )

        ribbons = ribbons.filter(ImageFilter.GaussianBlur(19))
        base = Image.alpha_composite(base, ribbons)

        # Soft deep text zones retain contrast over the brighter gradients
        # without interrupting the continuous color transition.
        text_scrims = Image.new("RGBA", (width, height), (0, 0, 0, 0))
        scrim_draw = ImageDraw.Draw(text_scrims)
        scrim_draw.rounded_rectangle((265, 55, 950, 240), radius=52, fill=(3, 13, 31, 102))
        scrim_draw.rounded_rectangle((1015, 47, 1645, 253), radius=50, fill=(3, 13, 31, 96))
        base = Image.alpha_composite(base, text_scrims.filter(ImageFilter.GaussianBlur(25)))

        buffer = BytesIO()
        base.save(buffer, format="PNG", optimize=True)
        _CERTIFICATE_HEADER_BACKGROUND = buffer.getvalue()

    return ImageReader(BytesIO(_CERTIFICATE_HEADER_BACKGROUND))


def _get_company_profile() -> dict[str, Any]:
    """Return active CompanyInfo branding (logo, name, motto, contact)."""
    profile = {
        "name": "NAIROBI CITY WATER & SEWERAGE COMPANY",
        "motto": "Enabling Quality Living",
        "address": "",
        "location": "",
        "phone": "",
        "email": "",
        "logo_reader": None,
        "watermark_reader": None,
    }
    try:
        from CompanyInfo.models import CompanyInfo

        ci = CompanyInfo.get_solo()
        if ci is not None:
            if getattr(ci, "name", None):
                profile["name"] = str(ci.name).strip()
            if getattr(ci, "motto", None):
                profile["motto"] = str(ci.motto).strip()
            if getattr(ci, "address", None):
                profile["address"] = str(ci.address).strip()
            if getattr(ci, "location", None):
                profile["location"] = str(ci.location).strip()
            if getattr(ci, "phone_number", None):
                profile["phone"] = str(ci.phone_number).strip()
            if getattr(ci, "email", None):
                profile["email"] = str(ci.email).strip()
            if getattr(ci, "logo", None) and getattr(ci.logo, "name", ""):
                profile["logo_reader"] = _company_header_logo_reader(ci.logo)
                profile["watermark_reader"] = _image_to_reader(create_logo_watermark(ci.logo))
    except Exception:
        pass
    return profile


def _get_approver_laboratory_name(coa: Any) -> str:
    """Resolve the laboratory name from the CoA approver's assigned laboratory."""
    approved_by = getattr(coa, "approved_by", None)
    batch = getattr(coa, "batch", None)
    process = getattr(batch, "analysis_process", None) if batch else None
    actor = (
        approved_by
        or getattr(process, "qa_officer", None)
        or getattr(process, "approver", None)
    )
    if actor is not None:
        assigned_lab = getattr(actor, "assigned_lab", None)
        if assigned_lab and getattr(assigned_lab, "name", None):
            return str(assigned_lab.name).strip()

    plant_id = (
        getattr(actor, "assigned_treatment_plant_id", None)
        if actor is not None
        else None
    ) or getattr(coa, "treatment_plant_id", None)
    if plant_id:
        try:
            from laboratory.models import Laboratory

            lab = Laboratory.objects.filter(treatment_plant_id=plant_id).order_by("id").first()
            if lab and getattr(lab, "name", None):
                return str(lab.name).strip()
        except Exception:
            pass

    section = getattr(actor, "section", None) if actor is not None else None
    if section and getattr(section, "name", None):
        return str(section.name).strip()

    plant = getattr(coa, "treatment_plant", None)
    if plant and getattr(plant, "name", None):
        return f"{plant.name} Quality Control Laboratory"

    return str(getattr(coa, "coa_header", None) or "Water Quality & Chemical Analysis Laboratory").strip()


def _get_chemical_metadata(coa: Any) -> dict[str, str]:
    """Build organized chemical and consignment metadata from Chemical & ChemicalBatch."""
    batch = getattr(coa, "batch", None)
    chem = getattr(batch, "chemical", None) if batch else None
    unit = getattr(batch, "unit", None) or ""

    name = (getattr(chem, "name", None) if chem else None) or coa.chemical_name or "—"
    code = (getattr(chem, "code", None) if chem else None) or "—"
    grade = (getattr(chem, "grade", None) if chem else None) or "—"
    classification = (getattr(chem, "description", None) if chem else None) or "Water Treatment Chemical"

    wt_tol = getattr(chem, "weight_tolerance", None) if chem else None
    tol_str = f"±{wt_tol} {unit}".strip() if wt_tol is not None else "—"

    hydrometer_formula = (getattr(chem, "hydrometer_formula", None) if chem else None) or "—"

    qty_val = getattr(batch, "quantity_received", None) if batch else None
    if qty_val is None:
        qty_val = getattr(coa, "quantity", None)
    qty_str = f"{_number(qty_val, 2)} {unit}".strip() if qty_val is not None else "—"

    pkg_count = getattr(batch, "package_count", None) if batch else None
    pkg_wt = getattr(batch, "package_weight", None) if batch else None
    pkg_type = ""
    if batch and hasattr(batch, "get_package_type_display"):
        pkg_type = batch.get_package_type_display() or ""
    if pkg_count and pkg_wt:
        pkg_str = f"{pkg_count} × {_number(pkg_wt, 2)} {unit} {pkg_type}".strip()
    else:
        pkg_str = _choice_display(coa, "packaging_status")

    origin = (getattr(batch, "country_of_origin", None) if batch else None) or "—"
    expiry = _date(getattr(batch, "expiry_date", None)) if batch else "—"
    batch_no = None
    if batch:
        inspections = getattr(batch, "inspections", None)
        if inspections is not None:
            batch_no = (
                inspections.filter(
                    status="PASS",
                    report_approval_status__in=("APPROVED", "NOT_REQUIRED"),
                )
                .exclude(manufacturer_batch_number="")
                .order_by("-attempt")
                .values_list("manufacturer_batch_number", flat=True)
                .first()
            )

    return {
        "name": str(name),
        "formula_code": str(code),
        "grade": str(grade),
        "classification": str(classification),
        "weight_tolerance": tol_str,
        "hydrometer_formula": str(hydrometer_formula),
        "quantity": qty_str,
        "packaging": pkg_str,
        "origin": str(origin),
        "expiry_date": expiry,
        # Use the manufacturer's lot number captured at receipt inspection.
        # The internal batch/sample identifier is already shown separately.
        "batch_number": _safe(batch_no),
    }


def _paragraph(
    text: Any,
    width: float,
    font_size: float = 8,
    leading: float | None = None,
    color=SLATE,
    bold: bool = False,
    alignment=TA_LEFT,
):
    if leading is None:
        leading = font_size + 2

    value = _safe(
        text,
        "",
    )

    value = (
        value.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace("\n", "<br/>")
    )

    return Paragraph(
        value,
        ParagraphStyle(
            name="coa_dynamic",
            fontName=(
                BOLD_FONT
                if bold
                else BODY_FONT
            ),
            fontSize=font_size,
            leading=leading,
            textColor=color,
            alignment=alignment,
            spaceAfter=0,
            spaceBefore=0,
        ),
    )


def _draw_paragraph(
    c: canvas.Canvas,
    text: Any,
    x: float,
    y: float,
    width: float,
    font_size: float = 8,
    leading: float | None = None,
    color=SLATE,
    bold: bool = False,
    alignment=TA_LEFT,
):
    paragraph = _paragraph(
        text=text,
        width=width,
        font_size=font_size,
        leading=leading,
        color=color,
        bold=bold,
        alignment=alignment,
    )

    _, height = paragraph.wrap(
        width,
        PAGE_HEIGHT,
    )

    paragraph.drawOn(
        c,
        x,
        y - height,
    )

    return height


def _draw_label_value(
    c,
    label,
    value,
    x,
    y,
    width,
    label_width=70,
):
    c.setFillColor(MUTED)
    c.setFont(
        BOLD_FONT,
        6.5,
    )

    c.drawString(
        x,
        y,
        str(label).upper(),
    )

    _draw_paragraph(
        c,
        value,
        x + label_width,
        y + 1,
        width - label_width,
        font_size=8.2,
        leading=10,
        color=NAVY,
        bold=True,
    )


def _draw_section_header(
    c,
    number,
    title,
    y,
    subtitle=None,
):
    x = 42
    width = PAGE_WIDTH - 84

    c.setFillColor(NAVY)

    c.roundRect(
        x,
        y - 24,
        width,
        24,
        5,
        stroke=0,
        fill=1,
    )

    c.setFillColor(CYAN)

    c.roundRect(
        x,
        y - 24,
        28,
        24,
        5,
        stroke=0,
        fill=1,
    )

    c.setFillColor(WHITE)
    c.setFont(
        BOLD_FONT,
        8,
    )

    c.drawCentredString(
        x + 14,
        y - 16,
        str(number),
    )

    c.setFont(
        BOLD_FONT,
        8.5,
    )

    c.drawString(
        x + 38,
        y - 16,
        str(title).upper(),
    )

    if subtitle:
        c.setFont(
            BODY_FONT,
            6.5,
        )

        c.setFillColor(
            colors.HexColor("#D7E4F5")
        )

        c.drawRightString(
            x + width - 10,
            y - 16,
            str(subtitle),
        )

    return y - 34


def _draw_card(
    c,
    x,
    y,
    width,
    height,
    fill=WHITE,
    stroke=BORDER,
    radius=7,
    fill_alpha=1.0,
):
    c.saveState()
    try:
        c.setFillAlpha(fill_alpha)
    except Exception:
        pass
    c.setFillColor(fill)
    c.setStrokeColor(stroke)
    c.setLineWidth(0.55)

    c.roundRect(
        x,
        y - height,
        width,
        height,
        radius,
        stroke=1,
        fill=1,
    )
    c.restoreState()


def _draw_metric(
    c,
    x,
    y,
    width,
    label,
    value,
    accent=CYAN,
):
    _draw_card(
        c,
        x,
        y,
        width,
        54,
    )

    c.setFillColor(accent)

    c.roundRect(
        x,
        y - 54,
        4,
        54,
        2,
        stroke=0,
        fill=1,
    )

    c.setFillColor(MUTED)
    c.setFont(
        BOLD_FONT,
        6,
    )

    c.drawString(
        x + 12,
        y - 15,
        str(label).upper(),
    )

    c.setFillColor(NAVY)
    c.setFont(
        BOLD_FONT,
        15,
    )

    c.drawString(
        x + 12,
        y - 37,
        str(value),
    )


def _draw_status_badge(
    c,
    status,
    x,
    y,
    width=58,
    height=17,
):
    background, foreground = _status_colors(
        status
    )

    c.setFillColor(background)

    c.roundRect(
        x,
        y - height,
        width,
        height,
        4,
        stroke=0,
        fill=1,
    )

    c.setFillColor(foreground)
    c.setFont(
        BOLD_FONT,
        6.5,
    )

    c.drawCentredString(
        x + width / 2,
        y - 11.5,
        _status_text(status),
    )


def _table_row_height(
    values,
    widths,
    header=False,
):
    height = 24 if header else 25

    for value, width in zip(
        values,
        widths,
    ):
        text = _safe(
            value,
            "",
        )

        paragraph = _paragraph(
            text,
            width - 10,
            font_size=6.7 if header else 6.5,
            leading=8,
            color=WHITE if header else SLATE,
            bold=header,
        )

        _, paragraph_height = paragraph.wrap(
            width - 10,
            200,
        )

        height = max(
            height,
            paragraph_height + 8,
        )

    return min(
        max(height, 24),
        72,
    )


def _draw_grid(
    c,
    x,
    y,
    widths,
    rows,
    header=True,
):
    total_width = sum(widths)
    current_y = y

    for row_index, row in enumerate(rows):
        is_header = (
            header
            and row_index == 0
        )

        row_height = _table_row_height(
            row,
            widths,
            header=is_header,
        )

        fill = (
            NAVY
            if is_header
            else (
                WHITE
                if row_index % 2
                else LIGHT
            )
        )

        text_color = (
            WHITE
            if is_header
            else SLATE
        )

        c.setFillColor(fill)
        c.setStrokeColor(BORDER)

        c.rect(
            x,
            current_y - row_height,
            total_width,
            row_height,
            stroke=1,
            fill=1,
        )

        current_x = x

        for col_index, value in enumerate(row):
            col_width = widths[col_index]

            if col_index:
                c.line(
                    current_x,
                    current_y,
                    current_x,
                    current_y - row_height,
                )

            status_value = (
                value
                if isinstance(value, str)
                else ""
            )

            if (
                not is_header
                and col_index == len(row) - 1
                and status_value
                in {
                    "PASS",
                    "FAIL",
                    "N/A",
                    "NOT RATED",
                    "PENDING",
                }
            ):
                status = {
                    "PASS": "PASS",
                    "FAIL": "FAIL",
                    "N/A": "NA",
                    "NOT RATED": "NOT_RATED",
                    "PENDING": None,
                }[status_value]

                _draw_status_badge(
                    c,
                    status,
                    current_x + 4,
                    current_y - 5,
                    width=max(
                        42,
                        col_width - 8,
                    ),
                    height=15,
                )
            else:
                _draw_paragraph(
                    c,
                    value,
                    current_x + 5,
                    current_y - 5,
                    col_width - 10,
                    font_size=(
                        6.7
                        if is_header
                        else 6.5
                    ),
                    leading=8,
                    color=text_color,
                    bold=is_header,
                )

            current_x += col_width

        current_y -= row_height

    return current_y


def _load_qr(
    coa,
    qr_image,
):
    reader = _image_to_reader(
        qr_image
    )

    if reader:
        return reader

    try:
        stored_qr = getattr(
            coa,
            "qr_code",
            None,
        )

        if stored_qr:
            reader = _image_to_reader(
                stored_qr
            )

            if reader:
                return reader
    except Exception:
        pass

    payload = _serialize_verification_payload(
        coa
    )

    if not payload:
        return None

    return _image_to_reader(
        generate_qr_code(payload)
    )


def _load_watermark(
    coa,
    watermark,
):
    # The signed watermark file remains part of the approval record, while the
    # visible page uses a larger, softly faded copy of the company logo.
    return _get_company_profile().get("watermark_reader")


def _load_footer_image(coa):
    try:
        return _image_to_reader(
            getattr(
                coa,
                "footer_image",
                None,
            )
        )
    except Exception:
        return None


def _draw_watermark(
    c,
    reader,
):
    if reader is None:
        return

    c.saveState()
    try:
        source_width, source_height = reader.getSize()
        scale = min(470 / source_width, 470 / source_height)
        width, height = source_width * scale, source_height * scale
        c.drawImage(
            reader,
            (PAGE_WIDTH - width) / 2,
            (PAGE_HEIGHT - height) / 2 - 8,
            width=width,
            height=height,
            mask="auto",
        )
    except Exception:
        pass
    c.restoreState()


def _draw_celestial_background(c):
    """Lay down a subtle, print-friendly spiral of the company brand colors."""
    c.saveState()
    c.setFillColor(WHITE)
    c.rect(0, 0, PAGE_WIDTH, PAGE_HEIGHT, stroke=0, fill=1)
    c.drawImage(
        _certificate_brand_background(),
        0,
        0,
        width=PAGE_WIDTH,
        height=PAGE_HEIGHT,
        mask="auto",
    )
    c.setStrokeColor(BORDER)
    c.setLineWidth(0.45)
    c.roundRect(20, 24, PAGE_WIDTH - 40, PAGE_HEIGHT - 48, 5, stroke=1, fill=0)
    c.restoreState()


def _draw_top_accent(c):
    c.setFillColor(GREEN)
    c.rect(0, PAGE_HEIGHT - 3.5, PAGE_WIDTH, 3.5, stroke=0, fill=1)
    c.setFillColor(CYAN)
    c.rect(0, PAGE_HEIGHT - 6, PAGE_WIDTH, 2.5, stroke=0, fill=1)
    c.setFillColor(GOLD)
    c.rect(0, PAGE_HEIGHT - 8, PAGE_WIDTH, 2.0, stroke=0, fill=1)


def _draw_header(
    c,
    coa,
):
    margin = 34
    company = _get_company_profile()

    _draw_top_accent(c)
    header_bottom = PAGE_HEIGHT - 114
    c.saveState()
    c.drawImage(
        _certificate_header_background(),
        0,
        header_bottom,
        width=PAGE_WIDTH,
        height=PAGE_HEIGHT - header_bottom - 8,
        mask="auto",
    )
    c.restoreState()
    logo_reader = company.get("logo_reader")
    logo_x, logo_y, logo_size = margin, PAGE_HEIGHT - 91, 64
    if logo_reader:
        try:
            c.drawImage(
                logo_reader,
                logo_x,
                logo_y,
                width=logo_size,
                height=logo_size,
                preserveAspectRatio=True,
                anchor="c",
                mask="auto",
            )
        except Exception:
            logo_reader = None
    else:
        c.setStrokeColor(BLUE)
        c.setLineWidth(1.1)
        c.circle(logo_x + logo_size / 2, logo_y + logo_size / 2, logo_size / 2 - 2, stroke=1, fill=0)
        c.setFillColor(BLUE)
        c.setFont(BOLD_FONT, 9)
        c.drawCentredString(logo_x + logo_size / 2, logo_y + logo_size / 2 - 3, "NW")

    text_x = logo_x + logo_size + 10
    name_width = PAGE_WIDTH * 0.55 - text_x
    company_name_size = 10.0
    while (
        company_name_size > 7.2
        and pdfmetrics.stringWidth(company["name"], BOLD_FONT, company_name_size) > name_width
    ):
        company_name_size -= 0.2
    c.setFillColor(WHITE)
    c.setFont(BOLD_FONT, company_name_size)
    c.drawString(text_x, PAGE_HEIGHT - 42, company["name"])
    if company.get("motto"):
        c.setFillColor(colors.HexColor("#BDEBFF"))
        c.setFont(ITALIC_FONT, 7.0)
        c.drawString(text_x, PAGE_HEIGHT - 57, company["motto"][:60])

    contact_parts = [
        part for part in (
            company.get("address"),
            company.get("location"),
            f"Tel: {company['phone']}" if company.get("phone") else "",
        ) if part
    ]
    if contact_parts:
        contact_text = " · ".join(contact_parts)
        while contact_text and pdfmetrics.stringWidth(contact_text, BODY_FONT, 5.7) > name_width:
            contact_text = contact_text[:-1]
        if len(contact_text) < len(" · ".join(contact_parts)):
            contact_text = contact_text.rstrip(" ·") + "…"
        c.setFillColor(colors.HexColor("#E2ECF8"))
        c.setFont(BOLD_FONT, 5.9)
        c.drawString(text_x, PAGE_HEIGHT - 70, contact_text)
    if company.get("email"):
        c.setFillColor(colors.HexColor("#D7E9F8"))
        c.setFont(BOLD_FONT, 5.9)
        c.drawString(text_x, PAGE_HEIGHT - 81, company["email"])

    right_x = PAGE_WIDTH - margin
    c.setFillColor(colors.HexColor("#77E6D2"))
    c.setFont(BOLD_FONT, 6.8)
    c.drawRightString(right_x, PAGE_HEIGHT - 31, "QUALITY ASSURANCE  DEPARTMENT")
    c.setFillColor(WHITE)
    c.setFont(BOLD_FONT, 14.0)
    c.drawRightString(right_x, PAGE_HEIGHT - 49, "CERTIFICATE OF ANALYSIS")
    certificate_subtitle = str(getattr(coa, "title", "") or "").strip()
    if certificate_subtitle.casefold() not in {
        "certificate of analysis",
        "chemical analysis certificate",
    }:
        _draw_paragraph(
            c,
            certificate_subtitle,
            PAGE_WIDTH * 0.54,
            PAGE_HEIGHT - 54,
            right_x - PAGE_WIDTH * 0.54,
            font_size=6.2,
            leading=7.2,
            color=colors.HexColor("#D7E9F8"),
            alignment=TA_RIGHT,
        )

    cert_no = _safe(getattr(coa, "certificate_number", None), "CERTIFICATE NUMBER PENDING")
    approved = bool(getattr(coa, "is_approved", False))
    nonconforming = bool(getattr(coa, "has_failed_results", False))
    status_pill_text = (
        f"CERTIFIED  ·  {cert_no}"
        if approved
        else f"NON-CONFORMING  ·  {cert_no}"
        if nonconforming
        else f"DRAFT  ·  {cert_no}"
    )
    pill_w = 190
    pill_x = right_x - pill_w
    pill_y = PAGE_HEIGHT - 78
    c.saveState()
    try:
        c.setFillAlpha(0.52)
    except Exception:
        pass
    c.setFillColor(GREEN_BG if approved else RED_BG if nonconforming else LIGHT_BLUE)
    c.setStrokeColor(GREEN if approved else RED if nonconforming else BLUE)
    c.setLineWidth(0.7)
    c.roundRect(pill_x, pill_y, pill_w, 16, 3, stroke=1, fill=1)
    c.restoreState()
    c.setFillColor(GREEN if approved else RED if nonconforming else BLUE)
    c.setFont(BOLD_FONT, 6.2)
    c.drawCentredString(pill_x + pill_w / 2, pill_y + 5.4, status_pill_text)

    c.setStrokeColor(GREEN)
    c.setLineWidth(1.5)
    c.line(margin, header_bottom, right_x, header_bottom)
    c.setStrokeColor(CYAN)
    c.setLineWidth(0.6)
    c.line(margin, header_bottom - 2.2, margin + 98, header_bottom - 2.2)

    return header_bottom - 3


def _draw_certificate_identity(
    c,
    coa,
    y,
):
    x = 42
    width = PAGE_WIDTH - 84

    _draw_card(
        c,
        x,
        y,
        width,
        72,
    )

    left = x + 14
    right = x + width / 2 + 8

    values = (
        (
            "CERTIFICATE ID",
            _safe(getattr(coa, "certificate_number", None), "CERTIFICATE NUMBER PENDING"),
        ),
        (
            "SAMPLE ID",
            _safe(coa.sample_id),
        ),
        (
            "BATCH ID",
            _safe(coa.batch_id),
        ),
        (
            "REPORT DATE",
            _datetime(coa.date_of_report),
        ),
    )

    for index, (
        label,
        value,
    ) in enumerate(values):
        column = index % 2
        row = index // 2

        draw_x = (
            left
            if column == 0
            else right
        )

        draw_y = (
            y - 19 - row * 27
        )

        _draw_label_value(
            c,
            label,
            value,
            draw_x,
            draw_y,
            width / 2 - 30,
        )

    integrity = getattr(
        coa,
        "integrity_status",
        None,
    )

    badge = {
        "VALID": (
            GREEN,
            "● VERIFIED",
        ),
        "INVALID": (
            RED,
            "● INVALID",
        ),
        "UNVERIFIED": (
            AMBER,
            "● UNVERIFIED",
        ),
    }.get(
        integrity,
        (
            MUTED,
            "● UNAPPROVED",
        ),
    )

    badge_color, badge_text = badge

    c.setFillColor(badge_color)

    c.roundRect(
        x + width - 92,
        y - 20,
        78,
        18,
        5,
        stroke=0,
        fill=1,
    )

    c.setFillColor(WHITE)
    c.setFont(
        BOLD_FONT,
        6.5,
    )

    c.drawCentredString(
        x + width - 53,
        y - 13,
        badge_text,
    )

    return y - 82


def _draw_traceability(
    c,
    coa,
    y,
):
    y = _draw_section_header(
        c,
        "01",
        "Chemical & Delivery Traceability",
        y,
        "CHAIN OF CUSTODY",
    )

    x = 42
    width = PAGE_WIDTH - 84
    gap = 8
    card_width = (
        width - gap
    ) / 2

    quantity = _safe(
        getattr(
            coa,
            "quantity",
            None,
        )
    )

    left_data = (
        (
            "Chemical",
            coa.chemical_name,
        ),
        (
            "Supplier",
            coa.supplier_name,
        ),
        (
            "Quantity",
            quantity,
        ),
        (
            "Delivery Note",
            coa.delivery_note_number,
        ),
        (
            "Delivery Date",
            _date(coa.delivery_date),
        ),
    )

    right_data = (
        (
            "Delivered To",
            coa.delivered_to,
        ),
        (
            "Treatment Plant",
            getattr(
                coa.treatment_plant,
                "name",
                None,
            ),
        ),
        (
            "Packaging",
            _choice_display(
                coa,
                "packaging_status",
            ),
        ),
        (
            "Sampling Date",
            _date(coa.sampling_date),
        ),
        (
            "Analysis Date",
            _date(coa.analysis_date),
        ),
    )

    card_height = 103

    for card_x, data in (
        (x, left_data),
        (
            x + card_width + gap,
            right_data,
        ),
    ):
        _draw_card(
            c,
            card_x,
            y,
            card_width,
            card_height,
            fill=LIGHT,
        )

        current_y = y - 18

        for label, value in data:
            _draw_label_value(
                c,
                label,
                value,
                card_x + 12,
                current_y,
                card_width - 24,
            )

            current_y -= 18

    return y - card_height - 12


def _draw_conformity_summary(
    c,
    coa,
    y,
):
    stats = coa.get_result_statistics()

    y = _draw_section_header(
        c,
        "02",
        "Analytical Conformity",
        y,
        "QUALITY DISPOSITION",
    )

    metrics = (
        (
            "TOTAL",
            stats["total"],
            NAVY,
        ),
        (
            "APPLICABLE",
            stats["applicable"],
            BLUE,
        ),
        (
            "PASSED",
            stats["pass"],
            GREEN,
        ),
        (
            "FAILED",
            stats["fail"],
            RED,
        ),
        (
            "N/A",
            stats["na"],
            MUTED,
        ),
        (
            "NOT RATED",
            stats["not_rated"],
            AMBER,
        ),
        (
            "PASS RATE",
            f'{stats["pass_rate"]:.1f}%',
            CYAN_DARK,
        ),
    )

    x = 42
    gap = 7
    width = (
        PAGE_WIDTH
        - 84
        - gap * 6
    ) / 7

    for index, (
        label,
        value,
        accent,
    ) in enumerate(metrics):
        _draw_metric(
            c,
            x + index * (
                width + gap
            ),
            y,
            width,
            label,
            value,
            accent,
        )

    y -= 66

    if stats["pending"] > 0:
        disposition = "ANALYSIS INCOMPLETE"
        fill = AMBER_BG
        foreground = AMBER
        symbol = "!"
    elif stats["fail"] > 0 and stats["not_rated"] > 0:
        disposition = "NON-CONFORMING · LIMITS INCOMPLETE"
        fill = RED_BG
        foreground = RED
        symbol = "×"
    elif stats["fail"] > 0:
        disposition = "DOES NOT CONFORM"
        fill = RED_BG
        foreground = RED
        symbol = "×"
    elif stats["not_rated"] > 0:
        disposition = "CONFORMITY NOT DETERMINED"
        fill = AMBER_BG
        foreground = AMBER
        symbol = "?"
    else:
        disposition = "CONFORMS TO SPECIFICATION"
        fill = GREEN_BG
        foreground = GREEN
        symbol = "✓"

    _draw_card(
        c,
        42,
        y,
        PAGE_WIDTH - 84,
        52,
        fill=fill,
        stroke=foreground,
    )

    c.setFillColor(foreground)
    c.setFont(
        BOLD_FONT,
        19,
    )

    c.drawString(
        57,
        y - 34,
        symbol,
    )

    c.setFont(
        BOLD_FONT,
        10,
    )

    c.drawString(
        84,
        y - 23,
        "OVERALL LABORATORY DISPOSITION",
    )

    c.setFont(
        BOLD_FONT,
        12,
    )

    c.drawString(
        84,
        y - 39,
        disposition,
    )

    return y - 64


def _result_rows(coa):
    results = coa.get_results()

    rows = []

    for result in results:
        parameter = getattr(
            result,
            "parameter",
            None,
        )

        parameter_name = (
            getattr(
                parameter,
                "parameter_name",
                None,
            )
            or "Unspecified"
        )

        unit = (
            getattr(
                parameter,
                "unit",
                None,
            )
            or "—"
        )

        specification = _specification_text(
            parameter
        )

        method = _method_name(
            getattr(
                parameter,
                "method",
                None,
            )
        )

        version_value = getattr(
            parameter,
            "version",
            None,
        )

        version = (
            f"v{version_value}"
            if version_value
            else "—"
        )

        if result.value is not None:
            from ca.models import format_test_result_value

            result_value = format_test_result_value(result.value)
        elif result.textual_result:
            result_value = str(
                result.textual_result
            )
        else:
            result_value = "—"

        analyst = getattr(
            result,
            "analyst",
            None,
        )

        analyst_name = "—"

        if analyst:
            analyst_name = (
                analyst.get_full_name()
                or getattr(
                    analyst,
                    "username",
                    None,
                )
                or "—"
            )

        traceability_notes = []
        if getattr(result, "reference_standard_name", ""):
            traceability_notes.append(f"Std: {result.reference_standard_name}")
        if getattr(result, "reference_standard_lot", ""):
            traceability_notes.append(f"Std lot: {result.reference_standard_lot}")
        if getattr(result, "reagent_lot_numbers", ""):
            traceability_notes.append(f"Reagent lots: {result.reagent_lot_numbers}")
        if getattr(result, "expanded_uncertainty", None) is not None:
            traceability_notes.append(
                f"U={_number(result.expanded_uncertainty)} (k={_number(result.uncertainty_coverage_factor or 2)})"
            )
        if getattr(result, "instrument_calibration_id", None):
            traceability_notes.append(f"Calibration #{result.instrument_calibration_id}")
        instrument_snapshot = getattr(result, "instrument_snapshot", None) or {}
        if instrument_snapshot.get("name"):
            equipment_note = instrument_snapshot["name"]
            if instrument_snapshot.get("serial_number"):
                equipment_note += f" (SN {instrument_snapshot['serial_number']})"
            traceability_notes.append(f"Equipment: {equipment_note}")
        if instrument_snapshot.get("calibration_status"):
            due = instrument_snapshot.get("calibration_due_date") or "date not recorded"
            traceability_notes.append(f"Calibration {instrument_snapshot['calibration_status']} (due {due})")
        if instrument_snapshot.get("maintenance_status") in {"DUE", "OVERDUE"}:
            traceability_notes.append(
                f"Equipment maintenance {instrument_snapshot['maintenance_status']} "
                f"(due {instrument_snapshot.get('maintenance_due_date') or 'date not recorded'})"
            )
        remark = result.auto_remark or "—"
        if traceability_notes:
            remark = (remark + " · " + "; ".join(traceability_notes))[:500]

        rows.append(
            {
                "parameter": parameter_name,
                "method": method,
                "specification": specification,
                "result": result_value,
                "unit": unit,
                "status": result.status,
                "version": version,
                "analyst": analyst_name,
                "tested_at": _datetime(
                    result.tested_at
                ),
                "remark": remark,
            }
        )

    return rows


def _draw_results_table(
    c,
    coa,
    y,
):
    y = _draw_section_header(
        c,
        "03",
        "Analytical Results",
        y,
        "SPECIFICATION-AWARE RESULTS",
    )

    rows = _result_rows(coa)

    if not rows:
        _draw_card(
            c,
            42,
            y,
            PAGE_WIDTH - 84,
            44,
            fill=AMBER_BG,
            stroke=AMBER,
        )

        c.setFillColor(AMBER)
        c.setFont(
            BOLD_FONT,
            8,
        )

        c.drawString(
            55,
            y - 26,
            "No analytical results available.",
        )

        return y - 56

    table_width = PAGE_WIDTH - 84

    widths = [
        92,
        73,
        79,
        52,
        34,
        table_width - 92 - 73 - 79 - 52 - 34,
    ]

    table_rows = [
        [
            "PARAMETER",
            "METHOD",
            "SPECIFICATION",
            "RESULT",
            "UNIT",
            "STATUS",
        ]
    ]

    table_rows.extend(
        [
            [
                row["parameter"],
                row["method"],
                row["specification"],
                row["result"],
                row["unit"],
                _status_text(
                    row["status"]
                ),
            ]
            for row in rows
        ]
    )

    return _draw_grid(
        c,
        42,
        y,
        widths,
        table_rows,
        header=True,
    ) - 12


def _draw_observations(
    c,
    coa,
    y,
):
    y = _draw_section_header(
        c,
        "04",
        "Laboratory Observations",
        y,
        "CONTROLLED REMARKS",
    )

    observation = (
        coa.remarks
        or coa.generate_remarks()
    )

    summary = (
        coa.results_summary
        or coa.generate_results_summary()
    )

    _draw_card(
        c,
        42,
        y,
        PAGE_WIDTH - 84,
        82,
        fill=LIGHT,
    )

    c.setFillColor(NAVY)
    c.setFont(
        BOLD_FONT,
        7,
    )

    c.drawString(
        55,
        y - 17,
        "CERTIFICATE REMARK",
    )

    _draw_paragraph(
        c,
        observation,
        55,
        y - 24,
        PAGE_WIDTH - 110,
        font_size=8,
        leading=11,
        color=SLATE,
    )

    summary_y = y - 52

    c.setFillColor(MUTED)
    c.setFont(
        BOLD_FONT,
        6.5,
    )

    c.drawString(
        55,
        summary_y,
        "RESULT SUMMARY",
    )

    _draw_paragraph(
        c,
        summary,
        55,
        summary_y - 7,
        PAGE_WIDTH - 110,
        font_size=6.8,
        leading=9,
        color=MUTED,
    )

    return y - 94


def _draw_approval(
    c,
    coa,
    y,
    qr_reader,
    footer_reader=None,
):
    y = _draw_section_header(
        c,
        "05",
        "Authentication & Approval",
        y,
        "DOCUMENT AUTHORITY",
    )

    x = 42
    width = PAGE_WIDTH - 84
    card_height = 155

    _draw_card(
        c,
        x,
        y,
        width,
        card_height,
    )

    approved_by = getattr(
        coa,
        "approved_by",
        None,
    )

    approved_name = "Not approved"

    if approved_by:
        approved_name = (
            approved_by.get_full_name()
            or getattr(
                approved_by,
                "username",
                None,
            )
            or "Approved user"
        )

    approved_username = (
        getattr(
            approved_by,
            "username",
            None,
        )
        if approved_by
        else None
    )

    _draw_label_value(
        c,
        "Approved By",
        approved_name,
        x + 14,
        y - 20,
        230,
    )

    _draw_label_value(
        c,
        "Approval Date",
        _datetime(coa.approved_on),
        x + 14,
        y - 43,
        230,
    )

    _draw_label_value(
        c,
        "Account",
        approved_username,
        x + 14,
        y - 66,
        230,
    )

    _draw_label_value(
        c,
        "Integrity",
        getattr(
            coa,
            "integrity_status",
            None,
        ),
        x + 14,
        y - 89,
        230,
    )

    c.setFillColor(MUTED)
    c.setFont(
        BOLD_FONT,
        6,
    )

    c.drawString(
        x + 14,
        y - 112,
        "SHA-256 DOCUMENT FINGERPRINT",
    )

    _draw_paragraph(
        c,
        coa.verified_hash
        or "Not available",
        x + 14,
        y - 117,
        245,
        font_size=6.5,
        leading=8,
        color=NAVY,
        bold=True,
    )

    qr_x = x + width - 100
    qr_y = y - 12

    c.setFillColor(LIGHT_BLUE)

    c.roundRect(
        qr_x,
        qr_y - 105,
        82,
        105,
        8,
        stroke=0,
        fill=1,
    )

    if qr_reader:
        c.drawImage(
            qr_reader,
            qr_x + 7,
            qr_y - 83,
            width=68,
            height=68,
            preserveAspectRatio=True,
            mask="auto",
        )

    c.setFillColor(NAVY)
    c.setFont(
        BOLD_FONT,
        6,
    )

    c.drawCentredString(
        qr_x + 41,
        qr_y - 95,
        "SCAN TO VERIFY",
    )

    c.setFillColor(MUTED)
    c.setFont(
        BODY_FONT,
        5.5,
    )

    c.drawCentredString(
        qr_x + 41,
        qr_y - 103,
        "Certificate integrity",
    )

    if footer_reader:
        try:
            c.drawImage(
                footer_reader,
                x + 14,
                y - card_height + 8,
                width=180,
                height=25,
                preserveAspectRatio=True,
                anchor="sw",
                mask="auto",
            )
        except Exception:
            pass

    return y - card_height - 12


def _draw_signature(
    c,
    coa,
    y,
):
    approver = getattr(
        coa,
        "approved_by",
        None,
    )

    if not approver:
        return y

    cert = getattr(
        approver,
        "chemicalcertapprover",
        None,
    )

    if not cert:
        return y

    signature = getattr(
        cert,
        "signature",
        None,
    )

    if not signature:
        return y

    reader = _image_to_reader(
        signature
    )

    if not reader:
        return y

    c.setFillColor(MUTED)
    c.setFont(
        BODY_FONT,
        6,
    )

    c.drawString(
        300,
        y,
        "DIGITAL SIGNATURE",
    )

    c.drawImage(
        reader,
        300,
        y - 45,
        width=130,
        height=40,
        preserveAspectRatio=True,
        mask="auto",
    )

    return y - 55


def _draw_technical_traceability(
    c,
    coa,
    y,
):
    y = _draw_section_header(
        c,
        "06",
        "Technical Traceability",
        y,
        "ANALYTICAL AUDIT TRAIL",
    )

    rows = _result_rows(coa)

    if not rows:
        return y - 10

    widths = [
        78,
        75,
        72,
        65,
        100,
        80,
    ]

    table_rows = [
        [
            "PARAMETER",
            "SPEC. VERSION",
            "ANALYST",
            "TESTED",
            "OBSERVATION",
            "METHOD",
        ]
    ]

    table_rows.extend(
        [
            [
                row["parameter"],
                row["version"],
                row["analyst"],
                row["tested_at"],
                row["remark"],
                row["method"],
            ]
            for row in rows
        ]
    )

    return _draw_grid(
        c,
        42,
        y,
        widths,
        table_rows,
        header=True,
    ) - 10


def _draw_control_statement(
    c,
    coa,
    y,
):
    _draw_card(
        c,
        42,
        y,
        PAGE_WIDTH - 84,
        64,
        fill=NAVY,
        stroke=NAVY,
    )

    c.setFillColor(CYAN)
    c.setFont(
        BOLD_FONT,
        7,
    )

    c.drawString(
        55,
        y - 17,
        "DOCUMENT CONTROL",
    )

    text = (
        "This certificate is generated from the controlled "
        "chemical analysis record associated with the stated "
        "batch and sample. Approved certificate content is "
        "protected by the recorded verification hash."
    )

    _draw_paragraph(
        c,
        text,
        55,
        y - 25,
        PAGE_WIDTH - 110,
        font_size=6.5,
        leading=9,
        color=colors.HexColor(
            "#D8E5F5"
        ),
    )


def _draw_footer(
    c,
    coa,
    page_number,
):
    c.saveState()

    certificate_id = _safe(getattr(coa, "certificate_number", None), "CERTIFICATE NUMBER PENDING")
    sample_id = _safe(coa.sample_id, "")

    # Three raised brand stripes echo the supplied Nairobi Water standard.
    left, right = 30, PAGE_WIDTH - 30
    step_start = left + 78
    rise = 5.0
    stripe_height = 3.0
    for y, brand_color in ((20, GREEN), (12, CYAN), (4, GOLD)):
        path = c.beginPath()
        path.moveTo(left, y)
        path.lineTo(step_start, y)
        path.curveTo(step_start + 7, y, step_start + 7, y + rise, step_start + 14, y + rise)
        path.lineTo(right, y + rise)
        path.lineTo(right, y + rise - stripe_height)
        path.lineTo(step_start + 14, y + rise - stripe_height)
        path.curveTo(step_start + 7, y + rise - stripe_height, step_start + 7, y + stripe_height, step_start, y + stripe_height)
        path.lineTo(left, y + stripe_height)
        path.close()
        c.setFillColor(brand_color)
        c.drawPath(path, stroke=0, fill=1)

    c.setFillColor(MUTED)
    c.setFont(BODY_FONT, 5.6)
    c.drawString(34, 34, f"{certificate_id}  ·  {sample_id}")
    c.setFillColor(GREEN)
    c.setFont(BOLD_FONT, 5.4)
    c.drawCentredString(PAGE_WIDTH / 2, 34, "ISO 9001:2015 CERTIFIED")
    c.setFillColor(MUTED)
    c.setFont(BOLD_FONT, 5.4)
    c.drawRightString(PAGE_WIDTH - 34, 34, f"PAGE {page_number}")

    c.restoreState()


def _begin_page(
    c,
    coa,
    watermark_reader,
    page_number,
):
    _draw_watermark(
        c,
        watermark_reader,
    )

    y = _draw_header(
        c,
        coa,
    )

    return y


def _finish_page(
    c,
    coa,
    page_number,
):
    _draw_footer(
        c,
        coa,
        page_number,
    )

    c.showPage()


def _draw_compact_coa_results(c, coa, top, bottom):
    """Render every analytical result in the certificate's single-page table."""
    rows = _result_rows(coa)
    x = 34
    widths = [118, 100, 62, 50, PAGE_WIDTH - 68 - 118 - 100 - 62 - 50]
    table_width = sum(widths)
    headers = ["PARAMETER / METHOD", "SPECIFICATION", "RESULT", "STATUS", "ANALYST · TESTED · NOTE"]
    data = []
    for row in rows:
        parameter_method = f'{row["parameter"]}\n{row["method"]} · {row["version"]}'
        specification = row["specification"]
        traceability = f'{row["analyst"]} · {row["tested_at"]}'
        if row["remark"] and row["remark"] != "—":
            traceability += f'\n{row["remark"]}'
        data.append([
            parameter_method,
            specification,
            f'{row["result"]} {row["unit"]}'.strip(),
            _status_text(row["status"]),
            traceability,
        ])

    header_height = 21
    available_height = max(1, top - bottom)
    selected = None
    for font_size in (6.8, 6.4, 6.0, 5.6, 5.2, 4.8, 4.4, 4.0):
        leading = font_size + 1.25
        prepared = []
        total_height = header_height
        for row in data:
            paragraphs = [
                _paragraph(
                    value,
                    width - 8,
                    font_size=font_size,
                    leading=leading,
                    color=colors.HexColor("#13263D"),
                    bold=True,
                )
                for value, width in zip(row, widths)
            ]
            heights = [paragraph.wrap(width - 8, available_height)[1] for paragraph, width in zip(paragraphs, widths)]
            row_height = max(font_size + 5, max(heights, default=font_size) + 5)
            prepared.append((paragraphs, row_height))
            total_height += row_height
        if prepared:
            row_floor = min(
                64,
                max(20, (available_height - header_height) / len(prepared)),
            )
            prepared = [
                (paragraphs, max(row_height, row_floor))
                for paragraphs, row_height in prepared
            ]
            total_height = header_height + sum(row_height for _, row_height in prepared)
        selected = (font_size, leading, prepared, total_height)
        if total_height <= available_height:
            break

    font_size, leading, prepared, total_height = selected
    vertical_scale = min(1.0, available_height / total_height) if total_height else 1.0
    c.saveState()
    c.translate(0, top * (1 - vertical_scale))
    c.scale(1, vertical_scale)

    current_y = top
    c.saveState()
    try:
        c.setFillAlpha(0.72)
    except Exception:
        pass
    c.setFillColor(BLUE)
    c.rect(x, current_y - header_height, table_width, header_height, stroke=0, fill=1)
    c.restoreState()
    current_x = x
    for title, width in zip(headers, widths):
        _draw_paragraph(c, title, current_x + 5, current_y - 5, width - 10, font_size=5.9, leading=6.8, color=WHITE, bold=True)
        current_x += width
    current_y -= header_height

    if not prepared:
        c.saveState()
        try:
            c.setFillAlpha(0.34)
        except Exception:
            pass
        c.setFillColor(LIGHT)
        c.rect(x, current_y - 23, table_width, 23, stroke=0, fill=1)
        c.restoreState()
        _draw_paragraph(c, "No analytical results are recorded for this certificate.", x + 6, current_y - 7, table_width - 12, font_size=6.2, leading=7.2, color=NAVY, bold=True)
        current_y -= 23
    else:
        for index, (paragraphs, row_height) in enumerate(prepared):
            c.saveState()
            try:
                c.setFillAlpha(0.30 if index % 2 == 0 else 0.38)
            except Exception:
                pass
            c.setFillColor(WHITE if index % 2 == 0 else LIGHT_BLUE)
            c.setStrokeColor(BORDER)
            c.rect(x, current_y - row_height, table_width, row_height, stroke=1, fill=1)
            c.restoreState()
            current_x = x
            for column_index, (paragraph, width) in enumerate(zip(paragraphs, widths)):
                if column_index:
                    c.setStrokeColor(BORDER)
                    c.line(current_x, current_y, current_x, current_y - row_height)
                if column_index == 3:
                    _, status_color = _status_colors(rows[index]["status"])
                    c.setFillColor(status_color)
                    c.setFont(BOLD_FONT, max(4.0, font_size))
                    c.drawString(
                        current_x + 4,
                        current_y - row_height / 2 - max(4.0, font_size) / 2,
                        _status_text(rows[index]["status"]),
                    )
                else:
                    _, paragraph_height = paragraph.wrap(width - 8, row_height)
                    paragraph.drawOn(
                        c,
                        current_x + 4,
                        current_y - (row_height + paragraph_height) / 2,
                    )
                current_x += width
            current_y -= row_height

    c.restoreState()
    return top - vertical_scale * total_height


def _draw_compact_fitted_paragraph(c, text, x, top, width, max_height, *, font_size=5.8, color=SLATE, bold=True):
    """Fit free-form certificate text into its reserved one-page area."""
    paragraph = None
    paragraph_height = 0
    for size in (font_size, 5.0, 4.6, 4.2, 3.8, 3.4, 3.0):
        paragraph = _paragraph(text, width, font_size=size, leading=size + 0.8, color=color, bold=bold)
        _, paragraph_height = paragraph.wrap(width, max_height)
        if paragraph_height <= max_height:
            break
    vertical_scale = min(1.0, max_height / paragraph_height) if paragraph_height else 1.0
    c.saveState()
    c.translate(0, top * (1 - vertical_scale))
    c.scale(1, vertical_scale)
    paragraph.drawOn(c, x, top - paragraph_height)
    c.restoreState()


def _draw_compact_coa_body(c, coa, qr_reader, watermark_reader):
    """Draw a print-ready, Nairobi Water-branded Certificate of Analysis."""
    _draw_celestial_background(c)
    body_top = _draw_header(c, coa)
    margin = 34
    content_width = PAGE_WIDTH - 2 * margin
    chem_meta = _get_chemical_metadata(coa)
    lab_name = _get_approver_laboratory_name(coa)

    # 1. Certificate Identity Strip
    identity_top = body_top - 4
    identity_height = 38
    _draw_card(c, margin, identity_top, content_width, identity_height, fill=LIGHT_BLUE, stroke=BLUE, fill_alpha=0.42)
    identity = [
        ("CERTIFICATE NO.", _safe(getattr(coa, "certificate_number", None), "CERTIFICATE NUMBER PENDING")),
        ("SAMPLE ID", _safe(coa.sample_id)),
        ("BATCH REFERENCE", chem_meta["batch_number"]),
        ("REPORT ISSUED", _datetime(coa.date_of_report)),
    ]
    identity = [(label, " ".join(str(value).split())) for label, value in identity]
    # Size each identity cell from its actual label and value so none of the
    # four values wrap, and the certificate number gets only the room it needs.
    identity_padding = 8
    identity_font_size = 7.2
    label_widths = [pdfmetrics.stringWidth(label, BOLD_FONT, 5.8) for label, _ in identity]

    def required_identity_widths(font_size):
        return [
            max(label_width, pdfmetrics.stringWidth(value, BOLD_FONT, font_size)) + identity_padding * 2
            for label_width, (_, value) in zip(label_widths, identity)
        ]

    identity_widths = required_identity_widths(identity_font_size)
    if sum(identity_widths) > content_width:
        low_font_size, high_font_size = 4.8, identity_font_size
        for _ in range(18):
            candidate_size = (low_font_size + high_font_size) / 2
            if sum(required_identity_widths(candidate_size)) <= content_width:
                low_font_size = candidate_size
            else:
                high_font_size = candidate_size
        identity_font_size = low_font_size
        identity_widths = required_identity_widths(identity_font_size)

    # Keep the certificate cell tight; distribute remaining space to the
    # other three cells so the strip still spans its full width.
    extra_width = max(0, content_width - sum(identity_widths))
    other_width_total = sum(identity_widths[1:]) or 1
    identity_widths[1:] = [
        width + extra_width * width / other_width_total
        for width in identity_widths[1:]
    ]
    identity_offset = 0
    for index, (label, value) in enumerate(identity):
        cell_width = identity_widths[index]
        cell_x = margin + identity_offset + identity_padding
        if index:
            c.setStrokeColor(BORDER)
            c.setLineWidth(0.6)
            c.line(margin + identity_offset, identity_top - 5, margin + identity_offset, identity_top - identity_height + 5)
        c.setFillColor(CYAN_DARK)
        c.setFont(BOLD_FONT, 5.8)
        c.drawString(cell_x, identity_top - 12, label)
        c.setFillColor(BLUE)
        c.setFont(BOLD_FONT, identity_font_size)
        c.drawString(cell_x, identity_top - 25, value)
        identity_offset += cell_width
    identity_bottom = identity_top - identity_height

    # 2. Twin Organized Cards: Chemical Metadata Profile & Consignment / Laboratory Chain
    cards_top = identity_bottom - 6
    cards_height = 96
    card_gap = 10
    card_w = (content_width - card_gap) / 2

    # Left Card: Chemical Metadata Profile
    _draw_card(c, margin, cards_top, card_w, cards_height, fill=WHITE, stroke=BORDER, fill_alpha=0.40)
    c.setFillColor(BLUE)
    c.rect(margin + 1, cards_top - cards_height + 2, 3.2, cards_height - 4, stroke=0, fill=1)
    c.saveState()
    try:
        c.setFillAlpha(0.48)
    except Exception:
        pass
    c.setFillColor(LIGHT_BLUE)
    c.rect(margin + 4.2, cards_top - 16, card_w - 5.2, 15, stroke=0, fill=1)
    c.restoreState()
    c.setFillColor(BLUE)
    c.setFont(BOLD_FONT, 6.4)
    c.drawString(margin + 11, cards_top - 11.5, "CHEMICAL METADATA INFORMATION")

    chem_rows = [
        ("CHEMICAL NAME", chem_meta["name"]),
        ("FORMULA / CODE", chem_meta["formula_code"]),
        ("GRADE & CLASS", f'{chem_meta["grade"]} · {chem_meta["classification"]}'),
        ("WEIGHT TOLERANCE", chem_meta["weight_tolerance"]),
        ("HYDROMETER EQ.", chem_meta["hydrometer_formula"]),
        ("ORIGIN / EXPIRY", f'{chem_meta["origin"]} · Exp: {chem_meta["expiry_date"]}'),
    ]
    for idx, (lbl, val) in enumerate(chem_rows):
        row_y = cards_top - 26 - idx * 11.4
        c.setFillColor(SLATE)
        c.setFont(BOLD_FONT, 5.8)
        c.drawString(margin + 11, row_y, lbl)
        _draw_paragraph(c, val, margin + 84, row_y + 2, card_w - 92, font_size=6.5, leading=7.3, color=NAVY, bold=True)

    # Right Card: Consignment & Laboratory Chain
    right_card_x = margin + card_w + card_gap
    _draw_card(c, right_card_x, cards_top, card_w, cards_height, fill=WHITE, stroke=BORDER, fill_alpha=0.40)
    c.setFillColor(GREEN)
    c.rect(right_card_x + 1, cards_top - cards_height + 2, 3.2, cards_height - 4, stroke=0, fill=1)
    c.saveState()
    try:
        c.setFillAlpha(0.48)
    except Exception:
        pass
    c.setFillColor(WHITE)
    c.rect(right_card_x + 4.2, cards_top - 16, card_w - 5.2, 15, stroke=0, fill=1)
    c.restoreState()
    c.setFillColor(GREEN)
    c.setFont(BOLD_FONT, 6.4)
    c.drawString(right_card_x + 11, cards_top - 11.5, "CONSIGNMENT & LABORATORY TRACEABILITY")

    consign_rows = [
        ("LABORATORY", lab_name),
        ("SUPPLIER", coa.supplier_name or "—"),
        ("QUANTITY & PACK", f'{chem_meta["quantity"]} ({chem_meta["packaging"]})'),
        ("DELIVERY / D.N.", f'{_safe(coa.delivery_note_number)} · {_date(coa.delivery_date)}'),
        ("SAMPLED / TESTED", f'{_date(coa.sampling_date)} · {_date(coa.analysis_date)}'),
        ("PLANT / DEST.", f'{_safe(getattr(coa.treatment_plant, "name", None))} ({_safe(coa.delivered_to)})'),
    ]
    for idx, (lbl, val) in enumerate(consign_rows):
        row_y = cards_top - 26 - idx * 11.4
        c.setFillColor(SLATE)
        c.setFont(BOLD_FONT, 5.8)
        c.drawString(right_card_x + 11, row_y, lbl)
        _draw_paragraph(c, val, right_card_x + 80, row_y + 2, card_w - 88, font_size=6.5, leading=7.3, color=NAVY, bold=True)

    cards_bottom = cards_top - cards_height

    # 3. Conformity summary
    stats = coa.get_result_statistics()
    conformity_top = cards_bottom - 6
    conformity_height = 32
    _draw_card(c, margin, conformity_top, content_width, conformity_height, fill=WHITE, stroke=BORDER, fill_alpha=0.40)
    metrics = [
        ("PARAMETERS", stats["total"], BLUE),
        ("PASSED", stats["pass"], GREEN),
        ("FAILED", stats["fail"], RED),
        ("NOT RATED", stats["not_rated"], AMBER),
        ("PENDING", stats["pending"], AMBER),
        ("PASS RATE", f'{stats["pass_rate"]:.1f}%', CYAN_DARK),
    ]
    metric_width = 66
    for index, (label, value, color) in enumerate(metrics):
        metric_x = margin + 12 + index * metric_width
        c.setFillColor(SLATE)
        c.setFont(BOLD_FONT, 5.2)
        c.drawString(metric_x, conformity_top - 11, label)
        c.setFillColor(color)
        c.setFont(BOLD_FONT, 9.6)
        c.drawString(metric_x, conformity_top - 24, str(value))

    if stats["pending"]:
        disposition, status_color, badge_bg = "ANALYSIS INCOMPLETE", AMBER, AMBER_BG
    elif stats["fail"] and stats["not_rated"]:
        disposition, status_color, badge_bg = "NON-CONFORMING · LIMITS INCOMPLETE", RED, RED_BG
    elif stats["fail"]:
        disposition, status_color, badge_bg = "NON-CONFORMING · REPORT ONLY", RED, RED_BG
    elif stats["not_rated"]:
        disposition, status_color, badge_bg = "CONFORMITY NOT DETERMINED", AMBER, AMBER_BG
    else:
        disposition, status_color, badge_bg = "CONFORMS TO SPECIFICATION", GREEN, GREEN_BG
    badge_w = 158
    badge_x = PAGE_WIDTH - margin - badge_w - 8
    badge_y = conformity_top - 24.5
    c.saveState()
    try:
        c.setFillAlpha(0.64)
    except Exception:
        pass
    c.setFillColor(badge_bg)
    c.setStrokeColor(status_color)
    c.setLineWidth(0.8)
    c.roundRect(badge_x, badge_y, badge_w, 17, 4, stroke=1, fill=1)
    c.restoreState()
    c.setFillColor(status_color)
    c.setFont(BOLD_FONT, 6.4)
    c.drawCentredString(badge_x + badge_w / 2, badge_y + 5.8, disposition)
    conformity_bottom = conformity_top - conformity_height

    # 4. Specification-Aware Analytical Results Table
    results_title_y = conformity_bottom - 12
    c.setFillColor(BLUE)
    c.setFont(BOLD_FONT, 8.0)
    c.drawString(margin, results_title_y, "LABORATORY CHEMICAL ANALYSIS RESULTS")
    c.setFillColor(SLATE)
    c.setFont(BOLD_FONT, 5.6)
    c.drawRightString(PAGE_WIDTH - margin, results_title_y, "Method, KEBS/spec limits, 2dp measured value, analyst, test timestamp & evaluation")
    table_top = results_title_y - 5
    table_bottom = 204
    results_bottom = _draw_compact_coa_results(c, coa, table_top, table_bottom)

    # 5. Approval, official stamp and QR verification
    auth_top = 195
    auth_height = 154
    if stats["pending"]:
        statement_color, statement_bg = AMBER, AMBER_BG
        statement = "Testing or review is incomplete. This draft is not an issued Certificate of Analysis."
    elif stats["fail"] and stats["not_rated"]:
        statement_color, statement_bg = RED, RED_BG
        statement = "One or more results are outside approved limits. Other measured parameters have no approved acceptance limits, so full conformity cannot be determined. This report records results without authorizing chemical use."
    elif stats["fail"]:
        statement_color, statement_bg = RED, RED_BG
        statement = "One or more results are outside the applicable specification limits. This report records a non-conforming outcome."
    elif stats["not_rated"]:
        statement_color, statement_bg = AMBER, AMBER_BG
        statement = "One or more measured parameters have no configured acceptance limit. Results are reported for chemist assessment; conformity cannot be concluded for those parameters."
    elif getattr(coa, "is_approved", False):
        statement_color, statement_bg = GREEN, GREEN_BG
        statement = "The batch conforms to the specifications shown above, based on the laboratory results recorded for this sample."
    else:
        statement_color, statement_bg = BLUE, LIGHT_BLUE
        statement = "The recorded results are within specification. Formal approval is still required before this draft can be issued."

    statement_height = 44
    statement_top = results_bottom - 8
    statement_bottom = statement_top - statement_height
    if statement_bottom >= auth_top + 8:
        _draw_card(
            c,
            margin,
            statement_top,
            content_width,
            statement_height,
            fill=statement_bg,
            stroke=statement_color,
            radius=5,
            fill_alpha=0.32,
        )
        c.setFillColor(statement_color)
        c.rect(margin + 1, statement_top - statement_height + 2, 4, statement_height - 4, stroke=0, fill=1)
        c.setFillColor(statement_color)
        c.setFont(BOLD_FONT, 6.5)
        c.drawString(margin + 13, statement_top - 14, "QUALITY CONFORMITY STATEMENT")
        _draw_paragraph(
            c,
            statement,
            margin + 13,
            statement_top - 20,
            content_width - 26,
            font_size=7.0,
            leading=8.5,
            color=NAVY,
            bold=True,
        )

    _draw_card(c, margin, auth_top, content_width, auth_height, fill=LIGHT_BLUE, stroke=BORDER, fill_alpha=0.34)
    c.saveState()
    try:
        c.setFillAlpha(0.68)
    except Exception:
        pass
    c.setFillColor(BLUE)
    c.rect(margin + 1, auth_top - 16, content_width - 2, 15, stroke=0, fill=1)
    c.restoreState()
    c.saveState()
    try:
        c.setFillAlpha(0.72)
    except Exception:
        pass
    c.setFillColor(GREEN)
    c.rect(margin + 1, auth_top - 17, content_width - 2, 1.2, stroke=0, fill=1)
    c.restoreState()
    c.setFillColor(WHITE)
    c.setFont(BOLD_FONT, 6.0)
    c.drawString(margin + 10, auth_top - 11.5, "AUTHORIZATION, OFFICIAL CERTIFICATION SEAL & CRYPTOGRAPHIC INTEGRITY")
    c.setFillColor(WHITE)
    c.setFont(BOLD_FONT, 5.4)
    c.drawRightString(PAGE_WIDTH - margin - 10, auth_top - 11.5, f"ISSUING LAB: {lab_name.upper()}")

    # Far Right: QR Cryptographic Vault
    qr_size = 64
    qr_box_w = 78
    qr_x = PAGE_WIDTH - margin - qr_box_w - 8
    qr_y = auth_top - 28
    c.saveState()
    try:
        c.setFillAlpha(0.46)
    except Exception:
        pass
    c.setFillColor(CELESTIAL_BG)
    c.setStrokeColor(BLUE)
    c.setLineWidth(0.75)
    c.roundRect(qr_x, qr_y - 84, qr_box_w, 84, 5, stroke=1, fill=1)
    c.restoreState()
    if qr_reader:
        c.drawImage(qr_reader, qr_x + (qr_box_w - qr_size) / 2, qr_y - qr_size - 5, width=qr_size, height=qr_size, preserveAspectRatio=True, mask="auto")
    c.setFillColor(NAVY)
    c.setFont(BOLD_FONT, 5.4)
    c.drawCentredString(qr_x + qr_box_w / 2, qr_y - 78, "SCAN QR TO VERIFY")

    # Signature and rubber stamp sit directly on the shared light-blue field.
    seal_zone_w = 196
    seal_zone_x = qr_x - seal_zone_w - 10
    seal_zone_bottom = auth_top - auth_height + 8

    approved_by = getattr(coa, "approved_by", None)
    signature = getattr(getattr(approved_by, "chemicalcertapprover", None), "signature", None) if approved_by else None
    signature_reader = _image_to_reader(signature) if signature else None
    rubber_stamp = getattr(getattr(approved_by, "chemicalcertapprover", None), "rubber_stamp", None) if approved_by else None
    stamp_reader = _image_to_reader(rubber_stamp) if rubber_stamp else None

    sig_x = seal_zone_x + 8
    sig_w = 72
    if signature_reader:
        c.drawImage(signature_reader, sig_x + 4, seal_zone_bottom + 36, width=sig_w - 8, height=44, preserveAspectRatio=True, mask="auto")
    c.setStrokeColor(NAVY)
    c.setLineWidth(0.6)
    c.line(sig_x + 8, seal_zone_bottom + 34, sig_x + sig_w - 8, seal_zone_bottom + 34)
    c.setFillColor(NAVY)
    c.setFont(BOLD_FONT, 5.7)
    approved_name = (
        approved_by.get_full_name() or getattr(approved_by, "username", "Approved user")
        if approved_by else "Pending Approval"
    )
    c.drawCentredString(sig_x + sig_w / 2, seal_zone_bottom + 14, approved_name[:22])
    c.setFillColor(SLATE)
    c.setFont(BOLD_FONT, 5.2)
    c.drawCentredString(sig_x + sig_w / 2, seal_zone_bottom + 7, "Certifying Chemist")

    stamp_x = sig_x + sig_w + 8
    stamp_w = seal_zone_w - sig_w - 22
    if stamp_reader:
        c.drawImage(
            stamp_reader,
            stamp_x,
            seal_zone_bottom + 26,
            width=stamp_w,
            height=78,
            preserveAspectRatio=True,
            mask="auto",
        )
    else:
        c.setStrokeColor(colors.HexColor("#E2E8F0"))
        c.circle(stamp_x + stamp_w / 2, seal_zone_bottom + 62, 28, stroke=1, fill=0)
        c.setFillColor(SLATE)
        c.setFont(BOLD_FONT, 5.0)
        c.drawCentredString(stamp_x + stamp_w / 2, seal_zone_bottom + 60, "AWAITING STAMP")
    c.setFillColor(NAVY)
    c.setFont(BOLD_FONT, 5.4)
    c.drawCentredString(stamp_x + stamp_w / 2, seal_zone_bottom + 8, "OFFICIAL LABORATORY SEAL")

    text_x = margin + 10
    text_width = seal_zone_x - text_x - 10

    c.setFillColor(colors.HexColor("#17613B"))
    c.setFont(BOLD_FONT, 5.8)
    c.drawString(text_x, auth_top - 29, "QUALITY REMARKS")
    observation = coa.remarks or coa.generate_remarks() or "—"
    _draw_compact_fitted_paragraph(c, observation, text_x, auth_top - 33, text_width, 28, font_size=5.8, color=NAVY, bold=True)

    c.setFillColor(colors.HexColor("#17613B"))
    c.setFont(BOLD_FONT, 5.8)
    c.drawString(text_x, auth_top - 67, "RESULT SUMMARY")
    summary = (
        f'{stats["total"]} parameters · {stats["pass"]} pass · '
        f'{stats["fail"]} fail · {stats["pending"]} pending · '
        f'{stats["na"]} N/A · {stats["not_rated"]} not rated'
    )
    _draw_paragraph(c, summary, text_x, auth_top - 71, text_width, font_size=5.8, leading=6.8, color=NAVY, bold=True)

    c.setFillColor(colors.HexColor("#17613B"))
    c.setFont(BOLD_FONT, 5.8)
    c.drawString(text_x, auth_top - 89, "ISSUING LABORATORY & CERTIFIER")
    _draw_paragraph(
        c,
        f"{lab_name}  ·  Certified by {approved_name}  ·  {_datetime(coa.approved_on)}",
        text_x,
        auth_top - 93,
        text_width,
        font_size=5.8,
        leading=6.8,
        color=NAVY,
        bold=True,
    )

    c.setFillColor(SLATE)
    c.setFont(BOLD_FONT, 5.4)
    c.drawString(text_x, auth_top - 115, "CRYPTOGRAPHIC SHA-256 VERIFICATION FINGERPRINT")
    c.setFillColor(NAVY)
    c.setFont(MONO_FONT, 5.0)
    hash_val = _safe(coa.verified_hash, "Pending cryptographic seal")
    c.drawString(text_x, auth_top - 123, hash_val[:44])
    if len(hash_val) > 44:
        c.drawString(text_x, auth_top - 130, hash_val[44:])

    # Place the logo watermark over the translucent panels, after their fills,
    # so it remains visible through them while the dark, bold copy stays clear.
    _draw_watermark(c, watermark_reader)

def generate_coa_pdf(
    coa,
    qr_image: BytesIO | None = None,
    watermark: Image.Image | BytesIO | None = None,
) -> BytesIO:
    if coa is None:
        raise ValueError(
            "A ChemicalCoA instance is required."
        )

    buffer = BytesIO()

    pdf = canvas.Canvas(
        buffer,
        pagesize=A4,
        pageCompression=1,
    )

    pdf.setTitle(
        _safe(
            coa.title,
            "Certificate of Analysis",
        )
    )

    company = _get_company_profile()
    pdf.setAuthor(company["name"])

    pdf.setSubject(
        f"Chemical CoA {_safe(getattr(coa, 'certificate_number', None), 'PENDING')} - {_safe(coa.sample_id)}"
    )

    pdf.setCreator(f'{company["name"]} · Water Quality Management System')

    watermark_reader = _load_watermark(coa, watermark)
    qr_reader = _load_qr(coa, qr_image)
    _draw_compact_coa_body(pdf, coa, qr_reader, watermark_reader)
    _draw_footer(pdf, coa, 1)

    pdf.save()

    buffer.seek(0)

    return buffer
