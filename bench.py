from __future__ import annotations

import argparse
import cProfile
import json
import os
import pstats
import subprocess
import sys
import tempfile
import time
import tracemalloc
from pathlib import Path
from typing import Any

import cv2
import cryptography
import numpy
import psutil
import qrcode
import zxingcpp

import file_video
from tests.degrade import degraded_roundtrip

PROFILE_SAMPLE_BLOCKS = 12


class StageTimer:
    """Measure a named wall-clock stage."""

    def __init__(self, timings: dict[str, float], name: str) -> None:
        self.timings = timings
        self.name = name
        self.started = 0.0

    def __enter__(self) -> "StageTimer":
        self.started = time.perf_counter()
        return self

    def __exit__(self, exc_type, exc, traceback) -> None:
        self.timings[self.name] = time.perf_counter() - self.started


def _realistic_data(size: int) -> bytes:
    record = (
        b'{"type":"meeting_note","project":"GirGit",'
        b'"status":"in_progress","owner":"team","message":'
        b'"Review the document and preserve the original file integrity."}\n'
    )
    return (record * (size // len(record) + 1))[:size]


def _parse_size(value: str) -> int:
    normalized = value.strip().upper()
    multiplier = 1
    for suffix in ("MIB", "MB", "KIB", "KB"):
        if normalized.endswith(suffix):
            multiplier = 1024 ** (2 if suffix in ("MIB", "MB") else 1)
            normalized = normalized[:-len(suffix)]
            break
    size = int(normalized) * multiplier
    if size <= 0:
        raise ValueError("Test size must be positive.")
    return size


def _git_commit() -> str:
    result = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        capture_output=True,
        text=True,
        check=False,
    )
    return result.stdout.strip() if result.returncode == 0 else "unknown"


def _versions() -> dict[str, str]:
    binary, encoder = ("unknown", "unknown")
    try:
        binary, encoder = file_video._resolve_ffmpeg_encoder()
    except RuntimeError:
        pass
    return {
        "python": sys.version.split()[0],
        "numpy": numpy.__version__,
        "opencv": cv2.__version__,
        "cryptography": cryptography.__version__,
        "zxingcpp": getattr(zxingcpp, "__version__", "available"),
        "ffmpeg": binary,
        "encoder": encoder,
    }


def _peak_rss_mb() -> float:
    return psutil.Process().memory_info().rss / (1024 * 1024)


def _cpu_percent() -> float:
    return psutil.Process().cpu_percent(interval=None)


def run_tier(size: int, random: bool, output_dir: Path) -> dict[str, Any]:
    timings: dict[str, float] = {}
    process = psutil.Process()
    tracemalloc.start()
    started_total = time.perf_counter()

    input_path = output_dir / "benchmark.bin"
    input_path.write_bytes(os.urandom(size) if random else _realistic_data(size))

    with StageTimer(timings, "bundle"):
        archive = file_video._bundle_files([str(input_path)])
    with StageTimer(timings, "encrypt"):
        encrypted = file_video._encrypt_bundle(
            archive,
            "benchmark-only-password",
        )
    with StageTimer(timings, "split"):
        chunks = [
            encrypted[offset:offset + file_video.CHUNK_SIZE]
            for offset in range(0, len(encrypted), file_video.CHUNK_SIZE)
        ]

    profile = cProfile.Profile()
    with StageTimer(timings, "qr_generation_sample"):
        profile.enable()
        stream_id = os.urandom(8)
        sample_packets = []
        for index, chunk in enumerate(chunks[:PROFILE_SAMPLE_BLOCKS]):
            packet = file_video.FRAME_HEADER.pack(
                file_video.FRAME_MAGIC,
                stream_id,
                index,
                len(chunks),
                __import__("hashlib").sha256(chunk).digest()[:16],
            ) + chunk
            sample_packets.append(packet)
            file_video._make_qr_matrices(packet)
        profile.disable()

    with StageTimer(timings, "frame_assembly"):
        matrices = [
            file_video._make_qr_matrices(packet)
            for packet in sample_packets
        ]
        frames = [
            file_video._make_qr_frame(
                matrices[offset:offset + file_video.QR_TILE_COUNT]
            )
            for offset in range(0, len(matrices), file_video.QR_TILE_COUNT)
        ]

    output_frames = (
        (len(chunks) + file_video.QR_TILE_COUNT - 1)
        // file_video.QR_TILE_COUNT
        * file_video.FRAME_REPEAT_COUNT
    )

    video_path = output_dir / ("stress.mp4" if random else "benchmark.mp4")
    with StageTimer(timings, "encode_total"):
        file_video._write_video(
            encrypted,
            video_path,
            parallel_rendering=True,
        )

    with StageTimer(timings, "decode_video_read"):
        recovered = file_video._extract_encrypted_video(str(video_path))
    with StageTimer(timings, "decrypt"):
        recovered_archive = file_video._decrypt_bundle(
            recovered,
            "benchmark-only-password",
        )
    with StageTimer(timings, "extract_validate"):
        recovered_files, _ = file_video._validate_archive(recovered_archive)

    if recovered_archive != archive:
        raise AssertionError("Roundtrip archive changed.")
    if (
        len(recovered_files) != 1
        or recovered_files[0][0] != input_path.name
        or recovered_files[0][1] != input_path.read_bytes()
    ):
        raise AssertionError("Roundtrip file bytes changed.")

    degraded = degraded_roundtrip(video_path)
    timings["total"] = time.perf_counter() - started_total
    current, python_peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()

    profile_text = pstats.Stats(profile).strip_dirs().sort_stats("cumulative")
    profile_text.print_stats(10)

    return {
        "tier": "5MiB-stress" if size == 5 * 1024 * 1024 else f"{size}-bytes",
        "source_bytes": size,
        "archive_bytes": len(archive),
        "encrypted_bytes": len(encrypted),
        "blocks": len(chunks),
        "unique_frames": (
            (len(chunks) + file_video.QR_TILE_COUNT - 1)
            // file_video.QR_TILE_COUNT
        ),
        "output_frames": output_frames,
        "video_duration_seconds": output_frames / file_video.FRAME_RATE,
        "mp4_bytes": video_path.stat().st_size,
        "expansion_ratio": video_path.stat().st_size / size,
        "source_mb_per_second": (size / (1024 * 1024)) / timings["encode_total"],
        "decode_mb_per_second": (
            size / (1024 * 1024)
        ) / sum(
            timings[name]
            for name in (
                "decode_video_read",
                "decrypt",
                "extract_validate",
            )
        ),
        "stages_seconds": timings,
        "degraded_roundtrip": degraded,
        "peak_rss_mb": process.memory_info().rss / (1024 * 1024),
        "peak_rss_delta_mb": max(
            0.0,
            _peak_rss_mb() - psutil.Process().memory_info().rss / (1024 * 1024),
        ),
        "python_traced_peak_bytes": python_peak,
        "cpu_percent": _cpu_percent(),
        "environment": _versions(),
        "git_commit": _git_commit(),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Benchmark GirGit / VEIL.")
    parser.add_argument("--test-size", default="500KB")
    parser.add_argument("--stress", action="store_true")
    parser.add_argument("--tier50", action="store_true")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()

    sizes = []
    random_flags = []
    if args.stress:
        sizes.append(5 * 1024 * 1024)
        random_flags.append(True)
    elif args.tier50:
        sizes.append(50 * 1024 * 1024)
        random_flags.append(True)
    else:
        sizes.append(_parse_size(args.test_size))
        random_flags.append(False)

    bench_root = Path(".bench_tmp")
    bench_root.mkdir(parents=True, exist_ok=True)
    results = []
    with tempfile.TemporaryDirectory(dir=bench_root) as directory:
        root = Path(directory)
        for size, random in zip(sizes, random_flags):
            results.append(run_tier(size, random, root))

    output = results[0] if len(results) == 1 else {"tiers": results}
    if args.json:
        result_dir = Path("bench_results")
        result_dir.mkdir(parents=True, exist_ok=True)
        path = result_dir / ("baseline.json" if not output.get("tier") else f"{output['tier']}.json")
        path.write_text(json.dumps(output, indent=2), encoding="utf-8")
        print(path)
    print(json.dumps(output, indent=2))


if __name__ == "__main__":
    main()
