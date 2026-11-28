from __future__ import annotations

import subprocess

import file_video


def main() -> None:
    try:
        result = subprocess.run(
            ["nvidia-smi"],
            capture_output=True,
            text=True,
            check=False,
            timeout=10,
        )
    except (OSError, subprocess.TimeoutExpired):
        print("NVIDIA GPU: nvidia-smi unavailable")
    else:
        if result.returncode == 0:
            print("NVIDIA GPU:")
            print(result.stdout.strip())
        else:
            print("NVIDIA GPU: nvidia-smi found, but no usable GPU was reported")

    binaries = file_video._ffmpeg_binaries()
    if not binaries:
        print("FFmpeg: unavailable (install FFmpeg or imageio-ffmpeg)")
    for binary, bundled in binaries:
        origin = "imageio-ffmpeg bundled" if bundled else "system"
        encoders = file_video._available_ffmpeg_encoders(binary)
        print(f"FFmpeg ({origin}): {binary}")
        print("  H.264 encoders:", ", ".join(sorted(encoders)) or "none")

    try:
        binary, encoder = file_video._resolve_ffmpeg_encoder()
    except RuntimeError as error:
        print(f"Selected encoder: unavailable ({error})")
    else:
        print(f"Selected encoder: {encoder} ({binary})")


if __name__ == "__main__":
    main()
