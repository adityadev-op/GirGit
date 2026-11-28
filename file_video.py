import base64
import hashlib
import io
import json
import os
import shutil
import struct
import subprocess
import tempfile
import threading
import zipfile
from collections import deque
from collections.abc import Callable
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from urllib.parse import unquote, urlsplit

import cv2
import numpy as np
import qrcode
import zxingcpp
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from Encryption import (
    NONCE_LEN,
    SALT_LEN,
    _derive_aes_key,
)

BUNDLE_MAGIC = b"VLB1"
FRAME_MAGIC = b"VLQ1"
AAD = b"GIRGIT file bundle version 1"
FRAME_HEADER = struct.Struct(">4s8sII16s")
MAX_BUNDLE_BYTES = 1_073_741_824
MAX_FILES = 50
LEGACY_CHUNK_SIZE = 400
CHUNK_SIZE = 400
FRAME_REPEAT_COUNT = 3
FRAME_WIDTH = 1920
FRAME_HEIGHT = 1080
FRAME_RATE = 30.0
QR_LAYOUT = (3, 2)
QR_MODULE_PIXELS = 4
QR_TILE_COUNT = QR_LAYOUT[0] * QR_LAYOUT[1]
MAX_ARCHIVE_BYTES = MAX_BUNDLE_BYTES + 128 * 1024
MAX_ENCRYPTED_BYTES = (
    MAX_ARCHIVE_BYTES + len(BUNDLE_MAGIC) + SALT_LEN + NONCE_LEN + 16
)
MAX_FRAME_COUNT = (MAX_ENCRYPTED_BYTES + LEGACY_CHUNK_SIZE - 1) // LEGACY_CHUNK_SIZE
MAX_RENDER_WORKERS = 16
PARALLEL_RENDER_MIN_CHUNKS = 8
QR_WORKER_BATCH_SIZE = 4
FFMPEG_GOP_SIZE = 12
DEFAULT_DECRYPTED_DIRECTORY = Path(
    os.getenv(
        "GIRGIT_DECRYPTED_DIRECTORY",
        str(Path.home() / "Downloads" / "decryptedmaterial"),
    )
).expanduser()
_QR_THREAD_LOCAL = threading.local()


def _read_local_file(path: str) -> Path:
    parsed = urlsplit(path)
    if parsed.scheme:
        if parsed.scheme != "file" or parsed.netloc not in ("", "localhost"):
            raise ValueError("Only local file paths and file:// URLs are supported.")
        file_path = Path(unquote(parsed.path))
    else:
        file_path = Path(path).expanduser()
    if not file_path.is_file():
        raise FileNotFoundError(f"Input file does not exist: {file_path}")
    return file_path


def _bundle_files(file_paths: list[str]) -> bytes:
    if not file_paths:
        raise ValueError("Select at least one file to encode.")
    if len(file_paths) > MAX_FILES:
        raise ValueError(f"A bundle can contain at most {MAX_FILES} files.")

    files = [_read_local_file(path) for path in file_paths]
    names = [path.name for path in files]
    if len(names) != len(set(names)):
        raise ValueError("Selected files must have unique filenames.")

    total_size = sum(path.stat().st_size for path in files)
    if total_size > MAX_BUNDLE_BYTES:
        raise ValueError(
            f"Selected files total {total_size} bytes; the prototype limit is "
            f"{MAX_BUNDLE_BYTES} bytes (1 GiB)."
        )

    archive_buffer = io.BytesIO()
    manifest = []
    with zipfile.ZipFile(
        archive_buffer,
        mode="w",
        compression=zipfile.ZIP_DEFLATED,
        compresslevel=6,
    ) as archive:
        for path in files:
            data = path.read_bytes()
            archive.writestr(path.name, data)
            manifest.append(
                {
                    "name": path.name,
                    "size": len(data),
                    "sha256": hashlib.sha256(data).hexdigest(),
                }
            )
        archive.writestr(
            "manifest.json",
            json.dumps(manifest, separators=(",", ":"), ensure_ascii=True),
        )

    bundle = archive_buffer.getvalue()
    if len(bundle) > MAX_ARCHIVE_BYTES:
        raise ValueError("Bundled archive exceeds the supported size.")
    return bundle


def _encrypt_bundle(
    bundle: bytes,
    password: str,
    progress_callback: Callable[[int], None] | None = None,
) -> bytes:
    if not bundle:
        raise ValueError("Bundle must not be empty.")

    salt = os.urandom(SALT_LEN)
    nonce = os.urandom(NONCE_LEN)
    key = _derive_aes_key(password, salt)
    encryptor = Cipher(algorithms.AES(key), modes.GCM(nonce)).encryptor()
    encryptor.authenticate_additional_data(AAD)

    ciphertext = bytearray()
    chunk_size = 1024 * 1024
    processed = 0
    last_reported = 0
    if progress_callback is not None:
        progress_callback(0)
    for offset in range(0, len(bundle), chunk_size):
        chunk = bundle[offset:offset + chunk_size]
        ciphertext.extend(encryptor.update(chunk))
        processed += len(chunk)
        percent = min(processed * 100 // len(bundle), 99)
        if progress_callback is not None and percent != last_reported:
            progress_callback(percent)
            last_reported = percent

    ciphertext.extend(encryptor.finalize())
    ciphertext.extend(encryptor.tag)
    if progress_callback is not None and last_reported != 100:
        progress_callback(100)
    return BUNDLE_MAGIC + salt + nonce + bytes(ciphertext)


def _decrypt_bundle(
    encrypted: bytes,
    password: str,
    progress_callback: Callable[[int], None] | None = None,
) -> bytes:
    minimum_size = len(BUNDLE_MAGIC) + SALT_LEN + NONCE_LEN + 16
    maximum_size = len(BUNDLE_MAGIC) + SALT_LEN + NONCE_LEN + MAX_ARCHIVE_BYTES + 16
    if len(encrypted) < minimum_size or len(encrypted) > maximum_size:
        raise ValueError("Encrypted bundle has an invalid or unsupported size.")
    if not encrypted.startswith(BUNDLE_MAGIC):
        raise ValueError("Video does not contain a supported GirGit bundle.")

    salt_start = len(BUNDLE_MAGIC)
    nonce_start = salt_start + SALT_LEN
    ciphertext_start = nonce_start + NONCE_LEN
    salt = encrypted[salt_start:nonce_start]
    nonce = encrypted[nonce_start:ciphertext_start]
    key = _derive_aes_key(password, salt)

    ciphertext_and_tag = encrypted[ciphertext_start:]
    ciphertext = ciphertext_and_tag[:-16]
    tag = ciphertext_and_tag[-16:]
    decryptor = Cipher(
        algorithms.AES(key),
        modes.GCM(nonce, tag),
    ).decryptor()
    decryptor.authenticate_additional_data(AAD)

    plaintext = bytearray()
    chunk_size = 1024 * 1024
    processed = 0
    last_reported = 0
    if progress_callback is not None:
        progress_callback(0)
    try:
        for offset in range(0, len(ciphertext), chunk_size):
            chunk = ciphertext[offset:offset + chunk_size]
            plaintext.extend(decryptor.update(chunk))
            processed += len(chunk)
            percent = min(processed * 100 // len(ciphertext), 99)
            if progress_callback is not None and percent != last_reported:
                progress_callback(percent)
                last_reported = percent
        plaintext.extend(decryptor.finalize())
    except InvalidTag as error:
        raise ValueError("Decryption failed: incorrect password or damaged video.") from error
    if progress_callback is not None and last_reported != 100:
        progress_callback(100)
    return bytes(plaintext)


def _make_qr_matrices(encoded_packet: bytes) -> np.ndarray:
    qr = qrcode.QRCode(
        version=None,
        error_correction=qrcode.constants.ERROR_CORRECT_H,
        box_size=1,
        border=4,
    )
    encoded_text = base64.urlsafe_b64encode(encoded_packet).decode("ascii")
    qr.add_data(encoded_text, optimize=0)
    qr.best_fit()
    qr.makeImpl(False, 1)
    return np.asarray(qr.get_matrix(), dtype=np.uint8)


def _make_qr_matrices_batch(packets: list[bytes]) -> list[np.ndarray]:
    return [_make_qr_matrices(packet) for packet in packets]


def _make_qr_frame(
    matrices: list[np.ndarray],
    frame: np.ndarray | None = None,
) -> np.ndarray:
    if not matrices or len(matrices) > QR_TILE_COUNT:
        raise ValueError(f"A frame must contain between 1 and {QR_TILE_COUNT} QR codes.")

    if frame is None:
        frame = np.empty((FRAME_HEIGHT, FRAME_WIDTH), dtype=np.uint8)
    elif frame.shape != (FRAME_HEIGHT, FRAME_WIDTH) or frame.dtype != np.uint8:
        raise ValueError("Reusable frame buffer has an unexpected shape or type.")
    frame.fill(255)
    tile_width = FRAME_WIDTH // QR_LAYOUT[0]
    tile_height = FRAME_HEIGHT // QR_LAYOUT[1]
    for tile_index, matrix in enumerate(matrices):
        if matrix.ndim != 2 or matrix.shape[0] != matrix.shape[1]:
            raise ValueError("QR matrix must be a square 2D array.")
        qr_pixels = np.repeat(
            np.repeat(255 - matrix * 255, QR_MODULE_PIXELS, axis=0),
            QR_MODULE_PIXELS,
            axis=1,
        )
        qr_height, qr_width = qr_pixels.shape
        if qr_width > tile_width or qr_height > tile_height:
            raise ValueError(
                f"QR matrix of {matrix.shape[0]} modules does not fit its tile "
                f"at {QR_MODULE_PIXELS}px per module."
            )
        tile_row, tile_column = divmod(tile_index, QR_LAYOUT[0])
        tile_left = tile_column * tile_width
        tile_top = tile_row * tile_height
        left = tile_left + (tile_width - qr_width) // 2
        top = tile_top + (tile_height - qr_height) // 2
        frame[top:top + qr_height, left:left + qr_width] = qr_pixels
    return frame


def _available_ffmpeg_encoders(binary: str) -> set[str]:
    try:
        result = subprocess.run(
            [binary, "-hide_banner", "-encoders"],
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError:
        return set()
    if result.returncode != 0:
        return set()
    return {
        name
        for name in ("h264_nvenc", "libx264")
        if name in result.stdout
    }


def _ffmpeg_binaries() -> list[tuple[str, bool]]:
    binaries = []
    system_binary = shutil.which("ffmpeg")
    if system_binary:
        binaries.append((system_binary, False))
    try:
        import imageio_ffmpeg
    except ImportError:
        return binaries
    bundled_binary = imageio_ffmpeg.get_ffmpeg_exe()
    if bundled_binary and all(binary != bundled_binary for binary, _ in binaries):
        binaries.append((bundled_binary, True))
    return binaries


def _encoder_probe(binary: str, encoder: str) -> bool:
    command = [
        binary,
        "-hide_banner",
        "-loglevel",
        "error",
        "-f",
        "lavfi",
        "-i",
        "color=c=black:s=64x64:d=0.1",
        "-frames:v",
        "1",
        "-c:v",
        encoder,
        "-f",
        "null",
        "-",
    ]
    try:
        result = subprocess.run(
            command,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return result.returncode == 0


def _resolve_ffmpeg_encoder() -> tuple[str, str]:
    binaries = _ffmpeg_binaries()
    supported = [
        (binary, bundled, _available_ffmpeg_encoders(binary))
        for binary, bundled in binaries
    ]
    for wanted in ("h264_nvenc", "libx264"):
        for binary, _, encoders in supported:
            if wanted in encoders and _encoder_probe(binary, wanted):
                return binary, wanted
    bundled = next(
        (
            (binary, encoders)
            for binary, is_bundled, encoders in supported
            if is_bundled
        ),
        None,
    )
    if bundled:
        binary, encoders = bundled
        for encoder in ("libx264", "h264_nvenc"):
            if encoder in encoders and _encoder_probe(binary, encoder):
                return binary, encoder
    raise RuntimeError(
        "No usable H.264 FFmpeg encoder found. Install FFmpeg with libx264 "
        "or install imageio-ffmpeg."
    )


def _ffmpeg_command(
    binary: str,
    encoder: str,
    output_path: Path,
    frame_count: int,
) -> list[str]:
    command = [
        binary,
        "-hide_banner",
        "-loglevel",
        "error",
        "-y",
        "-f",
        "rawvideo",
        "-pix_fmt",
        "gray",
        "-s",
        f"{FRAME_WIDTH}x{FRAME_HEIGHT}",
        "-r",
        str(FRAME_RATE),
        "-i",
        "pipe:0",
        "-frames:v",
        str(frame_count),
        "-an",
        "-c:v",
        encoder,
    ]
    if encoder == "h264_nvenc":
        command.extend(["-preset", "p4", "-cq", "18", "-b:v", "0"])
    else:
        command.extend(["-preset", "veryfast", "-crf", "18"])
    command.extend(
        [
            "-pix_fmt",
            "yuv420p",
            "-g",
            str(FFMPEG_GOP_SIZE),
            "-movflags",
            "+faststart",
            str(output_path),
        ]
    )
    return command


def _write_raw_frames(
    raw_frames,
    output_path: Path,
    frame_count: int,
) -> None:
    binary, encoder = _resolve_ffmpeg_encoder()
    command = _ffmpeg_command(binary, encoder, output_path, frame_count)
    with tempfile.TemporaryFile() as stderr_file:
        process = subprocess.Popen(
            command,
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=stderr_file,
        )
        try:
            if process.stdin is None:
                raise RuntimeError("Could not open FFmpeg input stream.")
            for frame_bytes in raw_frames:
                if len(frame_bytes) != FRAME_WIDTH * FRAME_HEIGHT:
                    raise ValueError("Raw video frame has an unexpected byte length.")
                process.stdin.write(frame_bytes)
            process.stdin.close()
            return_code = process.wait()
        except (BrokenPipeError, OSError) as error:
            if process.stdin is not None and not process.stdin.closed:
                try:
                    process.stdin.close()
                except OSError:
                    pass
            return_code = process.wait()
            stderr_file.seek(0)
            details = stderr_file.read().decode("utf-8", errors="replace")[-2000:]
            raise RuntimeError(f"FFmpeg stopped while encoding video: {details}") from error
        except Exception:
            if process.stdin is not None and not process.stdin.closed:
                try:
                    process.stdin.close()
                except OSError:
                    pass
            process.wait()
            raise
        if return_code != 0:
            stderr_file.seek(0)
            details = stderr_file.read().decode("utf-8", errors="replace")[-2000:]
            raise RuntimeError(f"FFmpeg video encoding failed: {details}")
    if not output_path.is_file() or output_path.stat().st_size == 0:
        raise RuntimeError("FFmpeg did not produce an output video.")


def _write_video(
    encrypted: bytes,
    output_path: Path,
    progress_callback: Callable[[int], None] | None = None,
    parallel_rendering: bool = False,
) -> None:
    stream_id = os.urandom(8)
    total_chunks = (len(encrypted) + CHUNK_SIZE - 1) // CHUNK_SIZE
    unique_frame_count = (total_chunks + QR_TILE_COUNT - 1) // QR_TILE_COUNT
    output_frame_count = unique_frame_count * FRAME_REPEAT_COUNT
    workers = min(MAX_RENDER_WORKERS, os.cpu_count() or 1)
    use_parallel_rendering = (
        parallel_rendering
        and total_chunks >= PARALLEL_RENDER_MIN_CHUNKS
        and workers > 1
    )

    if progress_callback is not None:
        progress_callback(0)
    last_reported = 0
    processed_chunks = 0
    frame_buffer = np.empty((FRAME_HEIGHT, FRAME_WIDTH), dtype=np.uint8)

    def packet_batches():
        for batch_start in range(0, total_chunks, QR_WORKER_BATCH_SIZE):
            batch = []
            batch_end = min(batch_start + QR_WORKER_BATCH_SIZE, total_chunks)
            for index in range(batch_start, batch_end):
                start = index * CHUNK_SIZE
                chunk = encrypted[start:start + CHUNK_SIZE]
                digest = hashlib.sha256(chunk).digest()[:16]
                batch.append(
                    FRAME_HEADER.pack(
                        FRAME_MAGIC,
                        stream_id,
                        index,
                        total_chunks,
                        digest,
                    )
                    + chunk
                )
            yield batch

    def ordered_batch_results(executor, batches):
        pending = deque()
        batch_iterator = iter(batches)
        pending_limit = max(1, workers * 2)
        for _ in range(pending_limit):
            try:
                pending.append(executor.submit(_make_qr_matrices_batch, next(batch_iterator)))
            except StopIteration:
                break
        while pending:
            future = pending.popleft()
            yield future.result()
            try:
                pending.append(executor.submit(_make_qr_matrices_batch, next(batch_iterator)))
            except StopIteration:
                pass

    def raw_frames():
        nonlocal last_reported, processed_chunks
        pending_matrices = []

        def append_matrices(matrix_batches):
            nonlocal last_reported, processed_chunks
            for matrices in matrix_batches:
                pending_matrices.append(matrices)
                processed_chunks += 1
                if len(pending_matrices) == QR_TILE_COUNT:
                    frame_bytes = _make_qr_frame(
                        pending_matrices,
                        frame_buffer,
                    ).tobytes()
                    pending_matrices.clear()
                    for _ in range(FRAME_REPEAT_COUNT):
                        yield frame_bytes
                    if progress_callback is not None:
                        percent = min(processed_chunks * 100 // total_chunks, 99)
                        if percent != last_reported:
                            progress_callback(percent)
                            last_reported = percent

        batches = packet_batches()
        if use_parallel_rendering:
            with ProcessPoolExecutor(max_workers=workers) as executor:
                for result_batch in ordered_batch_results(executor, batches):
                    yield from append_matrices(result_batch)
        else:
            for packet_batch in batches:
                yield from append_matrices(_make_qr_matrices_batch(packet_batch))

        if pending_matrices:
            frame_bytes = _make_qr_frame(
                pending_matrices,
                frame_buffer,
            ).tobytes()
            for _ in range(FRAME_REPEAT_COUNT):
                yield frame_bytes
            if progress_callback is not None:
                progress_callback(99)

    _write_raw_frames(raw_frames(), output_path, output_frame_count)
    if progress_callback is not None:
        progress_callback(100)


def encode_files_to_video(
    file_paths: list[str],
    password: str,
    output_video_path: str | None = None,
    encryption_progress: Callable[[int], None] | None = None,
    video_progress: Callable[[int], None] | None = None,
    parallel_rendering: bool = False,
) -> str:
    """Bundle and encrypt local files, then encode the encrypted data as QR video frames."""
    bundle = _bundle_files(file_paths)
    encrypted = _encrypt_bundle(bundle, password, encryption_progress)

    if output_video_path:
        output_path = Path(output_video_path).expanduser()
        if output_path.suffix.lower() != ".mp4":
            raise ValueError("Encoded videos must use the .mp4 extension.")
    else:
        first_file = _read_local_file(file_paths[0])
        output_path = first_file.with_name(f"{first_file.stem}_girgit.mp4")

    if output_path.exists():
        raise FileExistsError(f"Output video already exists: {output_path}")
    if output_path.resolve() in {_read_local_file(path).resolve() for path in file_paths}:
        raise ValueError("Output video path must be different from every input file.")
    if not output_path.parent.is_dir():
        raise FileNotFoundError(f"Output folder does not exist: {output_path.parent}")

    try:
        _write_video(
            encrypted,
            output_path,
            video_progress,
            parallel_rendering,
        )
    except Exception:
        if output_path.exists():
            output_path.unlink()
        raise
    return str(output_path)


def _decode_frame_packet(text: str):
    try:
        encoded_packet = text.partition(".")[0]
        packet = base64.urlsafe_b64decode(encoded_packet.encode("ascii"))
    except (UnicodeEncodeError, ValueError):
        return None
    if len(packet) < FRAME_HEADER.size:
        return None

    magic, stream_id, index, total, digest = FRAME_HEADER.unpack_from(packet)
    chunk = packet[FRAME_HEADER.size:]
    if (
        magic != FRAME_MAGIC
        or total == 0
        or total > MAX_FRAME_COUNT
        or index >= total
        or not chunk
        or len(chunk) > CHUNK_SIZE
        or hashlib.sha256(chunk).digest()[:16] != digest
    ):
        return None
    return stream_id, index, total, chunk


def _decode_qr_frame(frame: np.ndarray, detector: cv2.QRCodeDetector) -> str:
    text, _, _ = detector.detectAndDecode(frame)
    if text:
        return text

    height, width = frame.shape[:2]
    center_x, center_y = width // 2, height // 2
    min_side = min(width, height)

    # QR frames may be resized or letterboxed by video transcoding services.
    # Search the full frame first, then likely centered QR regions at source-relative sizes.
    roi_sizes = {
        min_side,
        int(min_side * 0.98),
        int(min_side * 0.90),
    }
    for roi_size in roi_sizes:
        if roi_size <= 0 or roi_size > min_side:
            continue
        left = max(0, center_x - roi_size // 2)
        top = max(0, center_y - roi_size // 2)
        roi = frame[top:top + roi_size, left:left + roi_size]
        if roi.size == 0:
            continue

        text, _, _ = detector.detectAndDecode(roi)
        if text:
            return text

        # Lower-resolution copies can leave too few pixels per QR module.
        enlarged = cv2.resize(
            roi,
            None,
            fx=1.5,
            fy=1.5,
            interpolation=cv2.INTER_CUBIC,
        )
        text, _, _ = detector.detectAndDecode(enlarged)
        if text:
            return text

    return ""


def _decode_qr_tile(tile: np.ndarray) -> str:
    barcodes = zxingcpp.read_barcodes(tile)
    if barcodes:
        return barcodes[0].text
    detector = getattr(_QR_THREAD_LOCAL, "detector", None)
    if detector is None:
        detector = cv2.QRCodeDetector()
        _QR_THREAD_LOCAL.detector = detector
    text, _, _ = detector.detectAndDecode(tile)
    return text


def _qr_tiles(frame: np.ndarray) -> list[np.ndarray]:
    tile_width = FRAME_WIDTH // QR_LAYOUT[0]
    tile_height = FRAME_HEIGHT // QR_LAYOUT[1]
    return [
        frame[
            row * tile_height:(row + 1) * tile_height,
            column * tile_width:(column + 1) * tile_width,
        ]
        for row in range(QR_LAYOUT[1])
        for column in range(QR_LAYOUT[0])
    ]


def _extract_encrypted_video(
    video_path: str,
    progress_callback: Callable[[int], None] | None = None,
) -> bytes:
    path = _read_local_file(video_path)
    capture = cv2.VideoCapture(str(path))
    if not capture.isOpened():
        raise RuntimeError(f"Could not open video: {path}")

    detector = cv2.QRCodeDetector()
    stream_id = None
    total_chunks = None
    chunks: dict[int, bytes] = {}
    conflicting_chunks: set[int] = set()
    frame_count = int(capture.get(cv2.CAP_PROP_FRAME_COUNT))
    frames_scanned = 0
    last_reported = -1
    if progress_callback is not None:
        progress_callback(0)
    try:
        from concurrent.futures import ThreadPoolExecutor

        with ThreadPoolExecutor(max_workers=QR_TILE_COUNT) as tile_executor:
            previous_frame_signature = None
            while True:
                success, frame = capture.read()
                if not success:
                    break
                frames_scanned += 1
                frame_signature = frame[::8, ::8]
                duplicate_frame = False
                if previous_frame_signature is not None:
                    difference = cv2.absdiff(
                        frame_signature,
                        previous_frame_signature,
                    )
                    duplicate_frame = (
                        float(np.mean(difference)) < 0.25
                        and int(np.max(difference)) < 16
                    )
                previous_frame_signature = frame_signature.copy()
                if not duplicate_frame:
                    if frame.shape[1] == FRAME_WIDTH and frame.shape[0] == FRAME_HEIGHT:
                        texts = list(
                            tile_executor.map(_decode_qr_tile, _qr_tiles(frame))
                        )
                        if not all(texts):
                            found, multi_texts, _, _ = detector.detectAndDecodeMulti(frame)
                            if found:
                                texts.extend(multi_texts)
                    else:
                        texts = (_decode_qr_frame(frame, detector),)
                    for text in texts:
                        if not text:
                            continue
                        decoded = _decode_frame_packet(text)
                        if decoded is None:
                            continue
                        frame_stream_id, index, frame_total, chunk = decoded
                        if stream_id is None:
                            stream_id = frame_stream_id
                            total_chunks = frame_total
                        if frame_stream_id != stream_id or frame_total != total_chunks:
                            continue
                        previous = chunks.get(index)
                        if previous is not None and previous != chunk:
                            conflicting_chunks.add(index)
                        else:
                            chunks[index] = chunk

                if total_chunks is not None and len(chunks) == total_chunks:
                    break

                if progress_callback is not None and frame_count > 0:
                    percent = min(frames_scanned * 100 // frame_count, 99)
                    if percent != last_reported:
                        progress_callback(percent)
                        last_reported = percent
    finally:
        capture.release()

    if stream_id is None or total_chunks is None:
        raise ValueError("No readable GirGit QR frames were found in the video.")
    if conflicting_chunks:
        raise ValueError("Video contains conflicting data for one or more QR frames.")
    missing = [index for index in range(total_chunks) if index not in chunks]
    if missing:
        raise ValueError(
            f"Video is incomplete: recovered {len(chunks)} of {total_chunks} data blocks."
        )

    encrypted = b"".join(chunks[index] for index in range(total_chunks))
    if len(encrypted) > MAX_ENCRYPTED_BYTES:
        raise ValueError("Recovered data exceeds the supported bundle size.")
    if progress_callback is not None and last_reported != 100:
        progress_callback(100)
    return encrypted


def _validate_archive(
    bundle: bytes,
    progress_callback: Callable[[int], None] | None = None,
) -> tuple[list[tuple[str, bytes]], list[dict]]:
    try:
        archive = zipfile.ZipFile(io.BytesIO(bundle), mode="r")
    except zipfile.BadZipFile as error:
        raise ValueError("Decrypted data is not a valid file bundle.") from error

    with archive:
        entries = archive.infolist()
        if len(entries) > MAX_FILES + 1:
            raise ValueError("File bundle contains too many entries.")
        if len({entry.filename for entry in entries}) != len(entries):
            raise ValueError("File bundle contains duplicate archive entries.")
        if sum(entry.file_size for entry in entries) > MAX_BUNDLE_BYTES + 16_384:
            raise ValueError("File bundle expands beyond the supported size.")

        manifest_entry = next(
            (entry for entry in entries if entry.filename == "manifest.json"),
            None,
        )
        if manifest_entry is None:
            raise ValueError("File bundle has no manifest.")
        try:
            manifest = json.loads(archive.read(manifest_entry))
        except (json.JSONDecodeError, UnicodeDecodeError) as error:
            raise ValueError("File bundle manifest is invalid.") from error
        if not isinstance(manifest, list) or not manifest or len(manifest) > MAX_FILES:
            raise ValueError("File bundle manifest has an invalid file list.")

        manifest_total = 0
        manifest_names = set()
        for item in manifest:
            if not isinstance(item, dict):
                raise ValueError("File bundle manifest contains an invalid entry.")
            name = item.get("name")
            size = item.get("size")
            if (
                not isinstance(name, str)
                or not name
                or Path(name).name != name
                or name in {".", "..", "manifest.json"}
                or "/" in name
                or "\\" in name
                or name in manifest_names
                or not isinstance(size, int)
                or size < 0
            ):
                raise ValueError("File bundle contains an unsafe or invalid manifest entry.")
            manifest_names.add(name)
            manifest_total += size
        if manifest_total > MAX_BUNDLE_BYTES:
            raise ValueError("File bundle exceeds the supported total size.")

        expected_names = set()
        output_files = []
        total_size = 0
        for item_index, item in enumerate(manifest):
            name = item.get("name")
            if (
                not isinstance(name, str)
                or not name
                or Path(name).name != name
                or name in {".", "..", "manifest.json"}
                or "/" in name
                or "\\" in name
                or name in expected_names
            ):
                raise ValueError("File bundle contains an unsafe or duplicate filename.")
            expected_names.add(name)
            try:
                with archive.open(name) as entry:
                    data_buffer = bytearray()
                    digest = hashlib.sha256()
                    while chunk := entry.read(1024 * 1024):
                        data_buffer.extend(chunk)
                        digest.update(chunk)
                        if progress_callback is not None and manifest_total:
                            processed = total_size + len(data_buffer)
                            progress_callback(processed * 100 // manifest_total)
                    data = bytes(data_buffer)
            except KeyError as error:
                raise ValueError(f"File bundle is missing {name!r}.") from error
            if (
                not isinstance(item.get("size"), int)
                or item["size"] != len(data)
                or item.get("sha256") != digest.hexdigest()
            ):
                raise ValueError(f"File bundle integrity check failed for {name!r}.")
            total_size += len(data)
            output_files.append((name, data))
            if progress_callback is not None and manifest_total == 0:
                progress_callback((item_index + 1) * 100 // len(manifest))

        actual_names = {
            entry.filename for entry in entries if entry.filename != "manifest.json"
        }
        if actual_names != expected_names or total_size > MAX_BUNDLE_BYTES:
            raise ValueError("File bundle contents do not match its manifest.")
    return output_files, manifest


def decode_video_to_files(
    video_path: str,
    password: str,
    output_directory: str | None = None,
    decryption_progress: Callable[[int], None] | None = None,
    overall_progress: Callable[[int], None] | None = None,
) -> list[str]:
    """Recover, decrypt, and safely write files from a GirGit QR-frame video."""
    if overall_progress is not None:
        overall_progress(0)
    encrypted = _extract_encrypted_video(
        video_path,
        (
            lambda percent: overall_progress(percent * 60 // 100)
            if overall_progress is not None
            else None
        ),
    )
    bundle = _decrypt_bundle(
        encrypted,
        password,
        decryption_progress,
    )
    if overall_progress is not None:
        overall_progress(85)
    files, _ = _validate_archive(
        bundle,
        (
            lambda percent: overall_progress(85 + percent * 5 // 100)
            if overall_progress is not None
            else None
        ),
    )

    if output_directory:
        destination = Path(output_directory).expanduser()
    else:
        destination = DEFAULT_DECRYPTED_DIRECTORY
    if not destination.exists():
        destination.mkdir(parents=True, exist_ok=True)
    if not destination.is_dir():
        raise NotADirectoryError(f"Output path is not a directory: {destination}")

    targets = [destination / name for name, _ in files]
    existing = [str(path) for path in targets if path.exists()]
    if existing:
        raise FileExistsError(
            "Refusing to overwrite existing extracted file(s): " + ", ".join(existing)
        )

    written: list[Path] = []
    try:
        total_bytes = sum(len(data) for _, data in files)
        bytes_written = 0
        for target, (_, data) in zip(targets, files):
            written.append(target)
            with target.open("xb") as file:
                for offset in range(0, len(data), 1024 * 1024):
                    chunk = data[offset:offset + 1024 * 1024]
                    file.write(chunk)
                    bytes_written += len(chunk)
                    if overall_progress is not None:
                        overall_progress(
                            90 + bytes_written * 9 // max(total_bytes, 1)
                        )
    except Exception:
        for path in written:
            path.unlink(missing_ok=True)
        raise

    if overall_progress is not None:
        overall_progress(100)
    return [str(path) for path in targets]
