# GirGit

**Hide in plain sight.**

GirGit is a local-first prototype for protecting files inside visual media. It bundles files, encrypts the bundle, encodes the encrypted data into repeated QR frames, and renders them as an MP4. The recipient can scan the video and recover the original files with the correct passphrase.

## Features

- Encode up to 50 files with a combined input size of up to 1 GiB.
- Encrypt file bundles with AES-GCM and a key derived using scrypt.
- Add a SHA-256 manifest and validate recovered archives before extraction.
- Render encrypted data as repeated QR frames in an MP4.
- Recover files from GirGit videos and refuse to overwrite existing files.
- Encrypt and decrypt short text payloads.
- Optionally embed or extract payloads in supported media with `media_steganography.py`.

## Requirements

- Python 3.10 or later
- FFmpeg available on `PATH`, or the bundled FFmpeg supplied by `imageio-ffmpeg`
- Dependencies listed in `requirements.txt`

Install dependencies:

```bash
python -m pip install -r requirements.txt
```

## Configuration

Copy `.env.example` to `.env` and set your encryption gate password:

```dotenv
GIRGIT_ENCRYPTION_PASSWORD=replace-with-a-strong-passphrase
GIRGIT_DECRYPTED_DIRECTORY=/absolute/path/to/recovered/files
```

`GIRGIT_ENCRYPTION_PASSWORD` is required by the CLI before encoding and by the standalone text encryption command. `GIRGIT_DECRYPTED_DIRECTORY` is optional; it sets the default extraction directory. If omitted, recovered files go to `~/Downloads/decryptedmaterial`.

Keep `.env` private. It is ignored by Git and must never be committed.

## Use

Start the interactive CLI:

```bash
python main.py
```

Choose `e` to encode files. Enter local file paths one per line, leave a blank line when finished, provide the configured gate password, and optionally choose an output MP4 path.

Choose `d` to recover files. Provide the local GirGit MP4 path, the passphrase used for encryption, and optionally an output directory.

### Text encryption

Encrypt a text message in the terminal:

```bash
python Encryption.py
```

Decrypt a framed payload with the `decryption.decrypt_message` function from Python:

```python
from decryption import decrypt_message

payload = bytes.fromhex("...")  # encrypted payload hex
message = decrypt_message(payload, "your-passphrase")
print(message)
```

## Project modules

| File | Purpose |
| --- | --- |
| `main.py` | Interactive file encode/decode workflow |
| `file_video.py` | File bundling, encryption, QR video generation, recovery, and safe extraction |
| `Encryption.py` | Text payload encryption and configured gate-password lookup |
| `decryption.py` | Text payload decryption |
| `media_steganography.py` | Embed or extract text payloads in supported media |
| `bench.py` | Performance benchmarks for encoding and recovery stages |
| `check_environment.py` | Check FFmpeg and available GPU encoders |
| `context.md` | Detailed project notes and guidance for a future API/server |

No HTTP API or server is currently implemented.

## Limits and recovery notes

The current prototype allows at most 50 files and 1 GiB of combined source data per bundle. Video size and duration can grow substantially with input size. QR repetition and error correction help with recovery, but video platforms can resize or recompress frames. Test recovery from any transcoded copy before relying on it.

## Development checks

See [VEIL_PROJECT_REPORT.md](VEIL_PROJECT_REPORT.md) for the complete system, benchmark, performance, conversion, security, and limitation report.

Check FFmpeg and encoder availability:

```bash
python check_environment.py
```

Compile the Python modules:

```bash
python -m compileall -q .
```
