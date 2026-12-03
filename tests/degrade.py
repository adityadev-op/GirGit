from __future__ import annotations

import subprocess
import tempfile
from pathlib import Path

import cv2

import file_video


def degraded_roundtrip(mp4_path: Path) -> dict[str, object]:
    """Create a scaled, H.264-recompressed, lightly blurred copy and test recovery."""
    with tempfile.TemporaryDirectory(prefix="girgit-degraded-") as directory:
        degraded = Path(directory) / "degraded.mp4"
        command = [
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-i",
            str(mp4_path),
            "-vf",
            "scale=1280:720:flags=bicubic,scale=1920:1080:flags=bicubic,gblur=sigma=0.6",
            "-b:v",
            "8M",
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-pix_fmt",
            "yuv420p",
            "-g",
            "12",
            str(degraded),
        ]
        process = subprocess.run(command, capture_output=True, check=False)
        if process.returncode != 0:
            return {"passed": False, "recovery_ratio": 0.0, "error": "ffmpeg failed"}

        try:
            recovered = file_video._extract_encrypted_video(str(degraded))
        except Exception as error:
            return {
                "passed": False,
                "recovery_ratio": 0.0,
                "error": type(error).__name__,
            }

        original = file_video._extract_encrypted_video(str(mp4_path))
        recovered_count = sum(a == b for a, b in zip(recovered, original))
        ratio = recovered_count / len(original) if original else 0.0
        capture = cv2.VideoCapture(str(degraded))
        success, _ = capture.read()
        capture.release()
        return {
            "passed": recovered == original,
            "recovery_ratio": ratio,
            "degraded_readable": bool(success),
        }
