from __future__ import annotations

import argparse
import cProfile
import hashlib
import os
import pstats
import tempfile
import time
from pathlib import Path

import file_video

PROFILE_SAMPLE_BLOCKS = 12


def _timed(function, *args):
    started = time.perf_counter()
    result = function(*args)
    return result, time.perf_counter() - started


def _realistic_data(size: int) -> bytes:
    record = (
        b'{"type":"meeting_note","project":"GirGit",'
        b'"status":"in_progress","owner":"team","message":'
        b'"Review the document and preserve the original file integrity."}\n'
    )
    return (record * (size // len(record) + 1))[:size]


def _chunks(data: bytes) -> list[bytes]:
    size = file_video.CHUNK_SIZE
    return [data[offset:offset + size] for offset in range(0, len(data), size)]


def _packets(chunks: list[bytes]) -> list[bytes]:
    stream_id = os.urandom(8)
    return [
        file_video.FRAME_HEADER.pack(
            file_video.FRAME_MAGIC,
            stream_id,
            index,
            len(chunks),
            hashlib.sha256(chunk).digest()[:16],
        )
        + chunk
        for index, chunk in enumerate(chunks)
    ]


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
        raise ValueError("Test size must be a positive number of bytes.")
    return size


def main() -> None:
    parser = argparse.ArgumentParser(description="Profile GirGit encoding stages.")
    parser.add_argument(
        "--test-size",
        default="500KB",
        help="Input size in bytes or with KB/MB suffix (default: 500KB).",
    )
    parser.add_argument(
        "--stress",
        action="store_true",
        help="Run the 5 MiB incompressible-data stress case.",
    )
    args = parser.parse_args()
    size = 5 * 1024 * 1024 if args.stress else _parse_size(args.test_size)
    data = os.urandom(size) if args.stress else _realistic_data(size)

    with tempfile.TemporaryDirectory(prefix="girgit-benchmark-") as directory:
        root = Path(directory)
        input_path = root / "benchmark.bin"
        input_path.write_bytes(data)
        archive, compress_seconds = _timed(
            file_video._bundle_files,
            [str(input_path)],
        )
        encrypted, encrypt_seconds = _timed(
            file_video._encrypt_bundle,
            archive,
            "benchmark-only-password",
        )
        chunks, chunk_seconds = _timed(_chunks, encrypted)
        packets = _packets(chunks)
        sample_count = min(len(packets), PROFILE_SAMPLE_BLOCKS)
        sample_packets = packets[:sample_count]

        profile = cProfile.Profile()
        started = time.perf_counter()
        profile.enable()
        sample_matrices = [
            file_video._make_qr_matrices(packet)
            for packet in sample_packets
        ]
        profile.disable()
        matrix_seconds = time.perf_counter() - started
        matrix_estimate = matrix_seconds * len(packets) / max(sample_count, 1)

        started = time.perf_counter()
        sample_frames = [
            file_video._make_qr_frame(
                sample_matrices[offset:offset + file_video.QR_TILE_COUNT]
            )
            for offset in range(0, len(sample_matrices), file_video.QR_TILE_COUNT)
        ]
        assembly_seconds = time.perf_counter() - started
        assembly_estimate = (
            assembly_seconds * len(packets) / max(sample_count, 1)
        )

        frame_count = (
            (len(chunks) + file_video.QR_TILE_COUNT - 1)
            // file_video.QR_TILE_COUNT
            * file_video.FRAME_REPEAT_COUNT
        )
        isolated_write_seconds = 0.0
        if frame_count and sample_frames:
            frame_bytes = sample_frames[0].tobytes()
            started = time.perf_counter()
            file_video._write_raw_frames(
                (frame_bytes for _ in range(frame_count)),
                root / "write-only.mp4",
                frame_count,
            )
            isolated_write_seconds = time.perf_counter() - started

        encrypted_path = root / "benchmark.mp4"
        started = time.perf_counter()
        file_video._write_video(encrypted, encrypted_path, parallel_rendering=True)
        end_to_end_render_seconds = time.perf_counter() - started

        started = time.perf_counter()
        recovered_encrypted = file_video._extract_encrypted_video(str(encrypted_path))
        recovered_archive = file_video._decrypt_bundle(
            recovered_encrypted,
            "benchmark-only-password",
        )
        recovered_files, _ = file_video._validate_archive(recovered_archive)
        roundtrip_seconds = time.perf_counter() - started
        if recovered_archive != archive:
            raise AssertionError("Encode/decode benchmark roundtrip changed the bytes.")
        if recovered_files != [(input_path.name, data)]:
            raise AssertionError("Recovered benchmark file differs from its input.")

        output_frames = frame_count
        print(
            f"Input: {size:,} bytes "
            f"({'random stress' if args.stress else 'repeated text fixture'})"
        )
        print(f"Compressed archive: {len(archive):,} bytes")
        print(f"Encrypted payload: {len(encrypted):,} bytes")
        print(f"QR data blocks: {len(chunks):,}")
        print(f"Video frames: {output_frames:,}")
        print(f"Video duration: {output_frames / file_video.FRAME_RATE:.2f}s")
        print("\nStage timings:")
        print(f"  Bundle/compress:         {compress_seconds:.3f}s")
        print(f"  Encrypt:                 {encrypt_seconds:.3f}s")
        print(f"  Chunk:                   {chunk_seconds:.3f}s")
        print(
            f"  QR matrix generation:   {matrix_seconds:.3f}s / {sample_count} "
            f"blocks (~{matrix_estimate:.3f}s full-run estimate)"
        )
        print(
            f"  Frame scale/assembly:    {assembly_seconds:.3f}s / "
            f"{len(sample_frames)} frames (~{assembly_estimate:.3f}s estimate)"
        )
        print(
            f"  Video write/encode only: {isolated_write_seconds:.3f}s / "
            f"{output_frames} frames"
        )
        print(f"  Full encode:             {end_to_end_render_seconds:.3f}s")
        print(f"  Decode + roundtrip:      {roundtrip_seconds:.3f}s")
        print(f"  Output video size:       {encrypted_path.stat().st_size:,} bytes")
        print("  Exact byte roundtrip:    PASS")
        print("\nBefore/after timing table (pre-change MP4V baseline):")
        print("| Stage | Before | After |")
        print("|---|---:|---:|")
        if args.stress:
            print(
                f"| Full 5 MiB render | 242s | "
                f"{end_to_end_render_seconds:.3f}s |"
            )
            print(
                f"| Video output size | 9.06 GB | "
                f"{encrypted_path.stat().st_size / (1024 ** 2):.1f} MiB |"
            )
        else:
            print(
                f"| Full 500 KB render | not measured | "
                f"{end_to_end_render_seconds:.3f}s |"
            )
        print(
            f"| Video-only write ({output_frames} frames) | not isolated | "
            f"{isolated_write_seconds:.3f}s |"
        )
        print(
            f"| QR matrix generation | ~22 ms/block measured | "
            f"{matrix_seconds / max(sample_count, 1) * 1000:.1f} ms/block |"
        )

        print("\ncProfile top 10 for sampled QR matrix generation:")
        pstats.Stats(profile).strip_dirs().sort_stats("cumulative").print_stats(10)


if __name__ == "__main__":
    main()
