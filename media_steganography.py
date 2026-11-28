import struct
from itertools import islice
from pathlib import Path
from urllib.parse import unquote, urlsplit

import cv2
import numpy as np

from Encryption import (
    LEN_PREFIX_FMT,
    LEN_PREFIX_SIZE,
    MAGIC_HEADER,
    MAX_MESSAGE_BYTES,
    NONCE_LEN,
    GCM_TAG_LEN,
    SALT_LEN,
)

IMAGE_SUFFIXES = {".bmp", ".jpeg", ".jpg", ".png", ".tif", ".tiff", ".webp"}
VIDEO_SUFFIXES = {".avi", ".m4v", ".mkv", ".mov", ".mp4", ".mpeg", ".mpg", ".webm"}
HEADER_SIZE = len(MAGIC_HEADER) + LEN_PREFIX_SIZE
MIN_BODY_SIZE = SALT_LEN + NONCE_LEN + GCM_TAG_LEN
MAX_BODY_SIZE = SALT_LEN + NONCE_LEN + MAX_MESSAGE_BYTES + GCM_TAG_LEN


def _local_path(path_or_url: str) -> Path:
    if not isinstance(path_or_url, str) or not path_or_url.strip():
        raise ValueError("Provide a non-empty local media path or file:// URL.")

    parsed = urlsplit(path_or_url)
    if parsed.scheme:
        if parsed.scheme != "file" or parsed.netloc not in ("", "localhost"):
            raise ValueError("Only local file paths and file:// URLs are supported.")
        path = Path(unquote(parsed.path))
    else:
        path = Path(path_or_url).expanduser()
    return path


def _media_kind(path: Path) -> str:
    suffix = path.suffix.lower()
    if suffix in IMAGE_SUFFIXES:
        return "image"
    if suffix in VIDEO_SUFFIXES:
        return "video"
    raise ValueError(f"Unsupported media file extension: {suffix or '(none)'}")


def _make_output_path(input_path: Path, kind: str) -> Path:
    suffix = ".png" if kind == "image" else ".avi"
    candidate = input_path.with_name(f"{input_path.stem}_stego{suffix}")
    index = 1
    while candidate.exists():
        candidate = input_path.with_name(f"{input_path.stem}_stego_{index}{suffix}")
        index += 1
    return candidate


def _validate_payload(payload: bytes) -> bytes:
    if not isinstance(payload, (bytes, bytearray)) or not payload:
        raise ValueError("Payload must be a non-empty bytes object.")
    return bytes(payload)


def _embed_bits_in_frame(frame: np.ndarray, bits: np.ndarray, bit_offset: int) -> int:
    channels = frame[..., :3].copy()
    flat = channels.reshape(-1)
    take = min(len(bits) - bit_offset, flat.size)
    if take:
        flat[:take] = (flat[:take] & 0xFE) | bits[bit_offset:bit_offset + take]
        frame[..., :3] = flat.reshape(channels.shape)
    return take


def _embed_payload_in_image(
    input_path: Path,
    payload: bytes,
    output_path: Path,
) -> None:
    image = cv2.imread(str(input_path), cv2.IMREAD_UNCHANGED)
    if image is None:
        raise RuntimeError(f"Could not read input image: {input_path}")
    if image.ndim == 2:
        image = cv2.cvtColor(image, cv2.COLOR_GRAY2BGR)
    if image.ndim != 3 or image.shape[2] not in (3, 4):
        raise ValueError("Image must have three color channels, with optional alpha.")

    bits = np.unpackbits(np.frombuffer(payload, dtype=np.uint8))
    capacity = image.shape[0] * image.shape[1] * 3
    if len(bits) > capacity:
        raise ValueError(
            f"Payload requires {len(bits)} bits, but image only has {capacity} bits capacity."
        )

    _embed_bits_in_frame(image, bits, 0)
    if not cv2.imwrite(str(output_path), image):
        raise RuntimeError(f"Could not write output image: {output_path}")


def _embed_payload_in_video(
    input_path: Path,
    payload: bytes,
    output_path: Path,
    fourcc_code: str,
) -> None:
    if len(fourcc_code) != 4:
        raise ValueError("Video codec code must contain exactly four characters.")

    capture = cv2.VideoCapture(str(input_path))
    if not capture.isOpened():
        raise RuntimeError(f"Could not open input video: {input_path}")

    fps = capture.get(cv2.CAP_PROP_FPS) or 30.0
    width = int(capture.get(cv2.CAP_PROP_FRAME_WIDTH))
    height = int(capture.get(cv2.CAP_PROP_FRAME_HEIGHT))
    total_frames = int(capture.get(cv2.CAP_PROP_FRAME_COUNT))
    if width <= 0 or height <= 0:
        capture.release()
        raise RuntimeError("Could not read valid video dimensions.")

    bits = np.unpackbits(np.frombuffer(payload, dtype=np.uint8))
    if total_frames > 0:
        capacity = total_frames * width * height * 3
        if len(bits) > capacity:
            capture.release()
            raise ValueError(
                f"Payload requires {len(bits)} bits, but video only has {capacity} bits capacity."
            )

    fourcc = cv2.VideoWriter_fourcc(*fourcc_code)
    writer = cv2.VideoWriter(
        str(output_path),
        fourcc,
        fps,
        (width, height),
        isColor=True,
    )
    if not writer.isOpened():
        capture.release()
        writer.release()
        raise RuntimeError(
            f"Could not initialize VideoWriter with codec '{fourcc_code}' "
            f"for {output_path}."
        )

    bit_offset = 0
    try:
        while True:
            success, frame = capture.read()
            if not success:
                break
            if frame.shape[:2] != (height, width) or frame.ndim != 3 or frame.shape[2] < 3:
                raise RuntimeError("Video contains a frame with unexpected dimensions.")
            if bit_offset < len(bits):
                bit_offset += _embed_bits_in_frame(frame, bits, bit_offset)
            writer.write(frame)
    finally:
        capture.release()
        writer.release()

    if bit_offset < len(bits):
        raise RuntimeError(
            f"Video stream ended early after embedding {bit_offset} of {len(bits)} bits."
        )


def embed_payload_in_media(
    input_media_path: str,
    payload: bytes,
    output_media_path: str | None = None,
    fourcc_code: str = "FFV1",
) -> str:
    """Embed payload bytes in an image or video, returning the output path."""
    payload = _validate_payload(payload)
    input_path = _local_path(input_media_path)
    if not input_path.is_file():
        raise FileNotFoundError(f"Input media file does not exist: {input_path}")

    kind = _media_kind(input_path)
    output_path = (
        _local_path(output_media_path)
        if output_media_path is not None
        else _make_output_path(input_path, kind)
    )
    if output_path.resolve() == input_path.resolve():
        raise ValueError("Output media path must be different from the input path.")
    if output_path.exists():
        raise FileExistsError(f"Output media file already exists: {output_path}")

    try:
        if kind == "image":
            if output_path.suffix.lower() != ".png":
                raise ValueError("Stego images must be saved as PNG to preserve embedded bits.")
            _embed_payload_in_image(input_path, payload, output_path)
        else:
            if output_path.suffix.lower() != ".avi":
                raise ValueError("Stego videos must be saved as AVI to preserve embedded bits.")
            _embed_payload_in_video(input_path, payload, output_path, fourcc_code)

        extracted = extract_payload_from_media(str(output_path))
        if extracted != payload:
            raise RuntimeError(
                "The output media did not preserve the embedded payload. "
                "Use a lossless image/video format and codec."
            )
    except Exception:
        if output_path.exists():
            output_path.unlink()
        raise

    return str(output_path)


def embed_payload_in_video(
    input_video_path: str,
    payload: bytes,
    output_video_path: str,
    fourcc_code: str = "FFV1",
) -> str:
    """Compatibility wrapper for embedding a payload specifically in a video."""
    return embed_payload_in_media(
        input_video_path,
        payload,
        output_video_path,
        fourcc_code,
    )


def _iter_media_bit_chunks(path: Path, kind: str):
    if kind == "image":
        image = cv2.imread(str(path), cv2.IMREAD_UNCHANGED)
        if image is None:
            raise RuntimeError(f"Could not read input image: {path}")
        if image.ndim == 2:
            image = cv2.cvtColor(image, cv2.COLOR_GRAY2BGR)
        if image.ndim != 3 or image.shape[2] not in (3, 4):
            raise ValueError("Image must have three color channels, with optional alpha.")
        yield (image[..., :3].reshape(-1) & 1).astype(np.uint8)
        return

    capture = cv2.VideoCapture(str(path))
    if not capture.isOpened():
        raise RuntimeError(f"Could not open input video: {path}")
    try:
        while True:
            success, frame = capture.read()
            if not success:
                break
            if frame.ndim != 3 or frame.shape[2] < 3:
                raise RuntimeError("Video contains a frame without three color channels.")
            yield (frame[..., :3].reshape(-1) & 1).astype(np.uint8)
    finally:
        capture.release()


def _iter_bytes_from_bit_chunks(bit_chunks):
    pending = np.empty(0, dtype=np.uint8)
    for bits in bit_chunks:
        combined = np.concatenate((pending, bits))
        byte_aligned_length = (len(combined) // 8) * 8
        if byte_aligned_length:
            yield from np.packbits(combined[:byte_aligned_length]).tobytes()
        pending = combined[byte_aligned_length:]


def _read_exact(byte_iterator, length: int, description: str) -> bytes:
    result = bytes(islice(byte_iterator, length))
    if len(result) != length:
        raise ValueError(f"Media does not contain a complete encrypted payload ({description}).")
    return result


def extract_payload_from_media(media_path: str) -> bytes:
    """Extract the framed encrypted payload from an image or lossless video."""
    path = _local_path(media_path)
    if not path.is_file():
        raise FileNotFoundError(f"Input media file does not exist: {path}")
    kind = _media_kind(path)

    bit_chunks = _iter_media_bit_chunks(path, kind)
    try:
        byte_iterator = _iter_bytes_from_bit_chunks(bit_chunks)
        try:
            header = _read_exact(byte_iterator, HEADER_SIZE, "header")
        except ValueError as error:
            raise ValueError(
                "No complete GirGit encrypted payload header was found in the media."
            ) from error
        if header[:len(MAGIC_HEADER)] != MAGIC_HEADER:
            raise ValueError(            "No GirGit encrypted payload was found in the media.")

        body_length = struct.unpack(
            LEN_PREFIX_FMT,
            header[len(MAGIC_HEADER):],
        )[0]
        if body_length < MIN_BODY_SIZE or body_length > MAX_BODY_SIZE:
            raise ValueError("Embedded payload size is invalid or unsupported.")

        return header + _read_exact(byte_iterator, body_length, "message data")
    finally:
        close = getattr(bit_chunks, "close", None)
        if close is not None:
            close()
