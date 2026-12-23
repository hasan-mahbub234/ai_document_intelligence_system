"""Image quality assessment and enhancement for OCR (OpenCV + Pillow)."""

import cv2
import numpy as np
from PIL import Image, ImageOps

Image.MAX_IMAGE_PIXELS = 120_000_000  # decompression-bomb guard (~11k x 11k)

MIN_SHORT_SIDE = 1000  # upscale small/low-res images so glyphs are big enough for the detector
MAX_LONG_SIDE = 4000  # downscale huge scans to bound OCR time and memory


def pil_to_rgb_array(img: Image.Image) -> np.ndarray:
    img = ImageOps.exif_transpose(img)  # honour camera orientation
    if img.mode in ("RGBA", "LA", "P"):
        img = img.convert("RGBA")
        bg = Image.new("RGBA", img.size, (255, 255, 255, 255))
        img = Image.alpha_composite(bg, img)
    return np.array(img.convert("RGB"))


def assess_quality(rgb: np.ndarray) -> dict:
    gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
    blur = float(cv2.Laplacian(gray, cv2.CV_64F).var())
    contrast = float(gray.std())
    h, w = gray.shape
    return {
        "width": int(w),
        "height": int(h),
        "sharpness": round(blur, 1),
        "contrast": round(contrast, 1),
        "is_blurry": blur < 100,
        "is_low_contrast": contrast < 35,
        "is_low_resolution": min(h, w) < 700,
    }


def _resize(rgb: np.ndarray) -> np.ndarray:
    h, w = rgb.shape[:2]
    short, long_ = min(h, w), max(h, w)
    scale = 1.0
    if short < MIN_SHORT_SIDE:
        scale = MIN_SHORT_SIDE / short
    if long_ * scale > MAX_LONG_SIDE:
        scale = MAX_LONG_SIDE / long_
    if abs(scale - 1.0) < 0.05:
        return rgb
    interp = cv2.INTER_CUBIC if scale > 1 else cv2.INTER_AREA
    return cv2.resize(rgb, (int(w * scale), int(h * scale)), interpolation=interp)


def estimate_skew(gray: np.ndarray) -> float:
    """Estimate text skew angle in degrees from the dominant orientation of text pixels."""
    inv = cv2.bitwise_not(gray)
    thresh = cv2.threshold(inv, 0, 255, cv2.THRESH_BINARY | cv2.THRESH_OTSU)[1]
    # merge characters into line blobs so the angle reflects text lines
    kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (max(15, gray.shape[1] // 60), 3))
    dil = cv2.dilate(thresh, kernel, iterations=1)
    contours, _ = cv2.findContours(dil, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    angles, weights = [], []
    for c in contours:
        (_, _), (w, h), ang = cv2.minAreaRect(c)
        if w < h:
            w, h = h, w
            ang = ang - 90
        if w < 40 or w < 3 * h:
            continue
        if ang < -45:
            ang += 90
        if ang > 45:
            ang -= 90
        angles.append(ang)
        weights.append(w)
    if not angles:
        return 0.0
    angle = float(np.average(angles, weights=weights))
    return angle if 0.3 <= abs(angle) <= 15 else 0.0


def deskew(rgb: np.ndarray, angle: float) -> np.ndarray:
    if angle == 0.0:
        return rgb
    h, w = rgb.shape[:2]
    m = cv2.getRotationMatrix2D((w / 2, h / 2), angle, 1.0)
    return cv2.warpAffine(rgb, m, (w, h), flags=cv2.INTER_CUBIC, borderMode=cv2.BORDER_REPLICATE)


def enhance_for_ocr(rgb: np.ndarray, quality: dict | None = None) -> tuple[np.ndarray, dict]:
    """Return an enhanced RGB image plus a record of the steps applied."""
    quality = quality or assess_quality(rgb)
    steps: list[str] = []
    out = _resize(rgb)
    if out.shape != rgb.shape:
        steps.append(f"resize:{rgb.shape[1]}x{rgb.shape[0]}->{out.shape[1]}x{out.shape[0]}")

    gray = cv2.cvtColor(out, cv2.COLOR_RGB2GRAY)
    angle = estimate_skew(gray)
    if angle:
        out = deskew(out, angle)
        gray = cv2.cvtColor(out, cv2.COLOR_RGB2GRAY)
        steps.append(f"deskew:{angle:.2f}")

    if quality.get("is_blurry") or quality.get("is_low_resolution"):
        gray = cv2.fastNlMeansDenoising(gray, None, h=12, templateWindowSize=7, searchWindowSize=21)
        sharpen = np.array([[0, -1, 0], [-1, 5, -1], [0, -1, 0]], dtype=np.float32)
        gray = cv2.filter2D(gray, -1, sharpen)
        steps.append("denoise+sharpen")
    elif float(gray.std()) > 0:
        gray = cv2.fastNlMeansDenoising(gray, None, h=7)
        steps.append("denoise")

    if quality.get("is_low_contrast"):
        clahe = cv2.createCLAHE(clipLimit=2.5, tileGridSize=(8, 8))
        gray = clahe.apply(gray)
        steps.append("clahe")

    return cv2.cvtColor(gray, cv2.COLOR_GRAY2RGB), {"steps": steps, "skew_deg": angle}
