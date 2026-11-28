from collections.abc import Callable
from getpass import getpass
from pathlib import Path

from Encryption import get_encryption_password
from file_video import (
    DEFAULT_DECRYPTED_DIRECTORY,
    MAX_BUNDLE_BYTES,
    decode_video_to_files,
    encode_files_to_video,
)

PROGRESS_BAR_WIDTH = 24


def _progress_bar(percent: int) -> str:
    completed = percent * PROGRESS_BAR_WIDTH // 100
    return f"[{'#' * completed}{'-' * (PROGRESS_BAR_WIDTH - completed)}] {percent:3d}%"


def _make_decode_progress_reporters() -> tuple[
    Callable[[int], None],
    Callable[[int], None],
]:
    state = {"decrypt": 0, "overall": 0}

    def render() -> None:
        print(
            "\r"
            f"Decrypting {_progress_bar(state['decrypt'])}  "
            f"Overall {_progress_bar(state['overall'])}",
            end="",
            flush=True,
        )

    def decryption_progress(percent: int) -> None:
        state["decrypt"] = percent
        render()

    def overall_progress(percent: int) -> None:
        state["overall"] = percent
        render()

    return decryption_progress, overall_progress


def _show_encryption_progress(percent: int) -> None:
    print(f"\rEncrypting bundle: {_progress_bar(percent)}", end="", flush=True)


def _show_video_progress(percent: int) -> None:
    print(f"\rRendering QR video: {_progress_bar(percent)}", end="", flush=True)


def _read_input_files() -> list[str]:
    print("Enter local file paths one per line (blank line when finished):")
    file_paths = []
    while True:
        path = input("> ").strip()
        if not path:
            break
        file_paths.append(str(Path(path).expanduser()))
    return file_paths


def main() -> None:
    action = input("Choose an action: (e)ncode files or (d)ecode video: ").strip().lower()

    if action == "e":
        file_paths = _read_input_files()
        password = getpass("Enter password: ")
        try:
            if password != get_encryption_password():
                print("Not allowed to encode.")
                return
        except (RuntimeError, ValueError) as error:
            print(f"Unable to encode files: {error}")
            return

        output_path = input("Output MP4 path (blank for automatic name): ").strip() or None
        try:
            video_path = encode_files_to_video(
                file_paths,
                password,
                output_path,
                _show_encryption_progress,
                _show_video_progress,
                parallel_rendering=True,
            )
        except (OSError, RuntimeError, ValueError) as error:
            print()
            print(f"Unable to encode files: {error}")
            return

        print()
        print("Encoded video:", video_path)
        print(
            f"Maximum combined input size: {MAX_BUNDLE_BYTES} bytes (1 GiB). "
            "Large bundles can produce extremely long videos; test any "
            "YouTube-transcoded copy before relying on it."
        )
        print("Completed successfully; exiting.")
        return
    elif action == "d":
        video_path = input("Enter the local encoded video path or file:// URL: ").strip()
        password = getpass("Enter password: ")
        output_directory = input(
            f"Output folder (blank for {DEFAULT_DECRYPTED_DIRECTORY}): "
        ).strip() or None
        decryption_progress, overall_progress = _make_decode_progress_reporters()
        try:
            extracted = decode_video_to_files(
                video_path,
                password,
                output_directory,
                decryption_progress,
                overall_progress,
            )
        except (OSError, RuntimeError, ValueError) as error:
            print()
            print(f"Unable to decode video: {error}")
            return

        print()
        print("Recovered files:")
        for path in extracted:
            print(" -", path)
        print("Completed successfully; exiting.")
        return
    else:
        print("Invalid choice. Enter 'e' to encode files or 'd' to decode a video.")


if __name__ == "__main__":
    main()
