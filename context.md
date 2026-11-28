# GirGit Project Context

## Overview

GirGit is a local-first file-protection prototype. It bundles selected files, encrypts the bundle, encodes the encrypted bytes into repeated QR frames, and renders those frames into an MP4 video. The MP4 can later be decoded to recover the original files with the correct passphrase.

The project name is GirGit. Environment variables use the `GIRGIT_` prefix.

## Core Features

- Bundles up to 50 files, totaling at most 1 GiB.
- Creates ZIP archives containing the selected files and a `manifest.json` SHA-256 manifest.
- Encrypts file bundles with AES-GCM and scrypt key derivation.
- Renders encrypted payloads as tiled QR frames in MP4 videos.
- Repeats frames for improved recovery after playback, transcoding, or resizing.
- Recovers files safely, validates the archive and manifest, and refuses to overwrite existing files.
- Supports direct media steganography for text payloads.
- Provides an interactive CLI. This document captures the project context and implementation guidance for a future HTTP API/server; no server is currently implemented.

## Main Modules

- `main.py` - Interactive terminal encode/decode workflow.
- `file_video.py` - File bundling, AES-GCM encryption/decryption, QR rendering, MP4 decoding, archive validation, and safe extraction.
- `Encryption.py` - Standalone encrypted text utilities and the GirGit gate passphrase from `.env`.
- `decryption.py` - Standalone encrypted text decryption.
- `media_steganography.py` - Embeds and extracts framed GirGit payloads in supported media.
- `bench.py` - Profiles QR generation, rendering, encoding, and recovery stages.
- `check_environment.py` - Reports FFmpeg and GPU encoder availability.
- `.env.example` - Configuration template.

## Configuration

Copy `.env.example` to `.env` and set:

- `GIRGIT_ENCRYPTION_PASSWORD`: Gate passphrase required for encoding and standalone text encryption.
- `GIRGIT_DECRYPTED_DIRECTORY`: Default directory used by the CLI and decode workflow when no output directory is supplied.

Example:

```dotenv
GIRGIT_ENCRYPTION_PASSWORD=replace-with-a-strong-passphrase
GIRGIT_DECRYPTED_DIRECTORY=/absolute/path/to/decrypted/files
```

Keep `.env` private and never commit it.

## Encoding Flow

1. Accept one or more local files.
2. Reject duplicate filenames and bundles over 1 GiB or 50 files.
3. Build a ZIP archive and add SHA-256 manifest entries.
4. Derive an AES key with scrypt.
5. Encrypt the ZIP with AES-GCM and GirGit additional data.
6. Split the ciphertext into QR packets.
7. Render repeated QR packets into an MP4.

Encoded outputs use the GirGit prefix for the MP4's automatic filename.

## Decoding Flow

1. Accept a GirGit MP4 or file URL.
2. Scan frames and reconstruct packet chunks.
3. Detect duplicate/conflicting/missing packets.
4. Decrypt the encrypted bundle.
5. Validate the ZIP archive and manifest.
6. Extract files without following unsafe archive paths.
7. Refuse to overwrite existing destination files.

## Future API/server implementation guidance

The project does not currently have an HTTP API or server. When adding one, keep it as a thin adapter around the existing module functions rather than reimplementing encoding, decoding, encryption, or archive validation.

### Existing operations to wrap

- `file_video.encode_files_to_video(file_paths, password, output_video_path=None, encryption_progress=None, video_progress=None, parallel_rendering=False)` accepts filesystem paths and returns the generated MP4 path.
- `file_video.decode_video_to_files(video_path, password, output_directory=None, decryption_progress=None, overall_progress=None)` accepts a local video path and returns extracted filesystem paths.
- `Encryption.encrypt_message(message, pin=None)` returns the framed encrypted text payload as bytes. If `pin` is omitted, it uses the configured GirGit encryption password.
- `decryption.decrypt_message(cipher_blob, pin)` accepts bytes and returns plaintext text.
- Limits and defaults are available as `file_video.MAX_BUNDLE_BYTES`, `file_video.MAX_FILES`, and `file_video.DEFAULT_DECRYPTED_DIRECTORY`.

The file encode/decode functions are synchronous and use filesystem paths, so an API should stage uploads in a private temporary directory and clean up reliably. For decode responses, package recovered files into a download archive or use an explicit download mechanism; do not expose arbitrary server-side paths.

### Suggested API surface

- `GET /health` — liveness check.
- `GET /api/info` — public limits and supported operations; do not return secrets.
- `POST /api/encode` — accept multiple uploaded files and a password, then return an MP4 download.
- `POST /api/decode` — accept one encoded video and a password, then return recovered files as an archive.
- `POST /api/encrypt` — accept a text message and optional password; return the payload encoded as hex or base64.
- `POST /api/decrypt` — accept an encoded payload and password; return the decrypted text.

These are design suggestions, not implemented endpoints.

### Server safety requirements

- Bind to `127.0.0.1` by default. Require deliberate configuration to expose the server to other hosts.
- Do not log passwords, uploaded contents, encrypted payloads, or secret configuration.
- Authenticate and authorize requests before allowing encode/decode operations; the local CLI's gate-password check is not a complete network authentication scheme.
- Enforce request-body and file-count limits before writing uploaded data. Preserve the existing 1 GiB and 50-file limits and apply a sensible cap to aggregate multipart overhead.
- Treat client filenames as untrusted; normalize to basenames, reject collisions, and never use a supplied filename as a directory path.
- Use private temporary directories, remove staged inputs and generated outputs on success and failure, and avoid returning server filesystem paths.
- Prevent accidental overwrite and path traversal. Continue to rely on `file_video` archive validation for recovered archives.
- Run long-running video work with bounded concurrency/timeouts and report failures explicitly. Do not silently convert errors into success responses.
- Use TLS and rate limiting before any non-local deployment.
- Decide and document retention, single-use downloads, and cleanup policy for generated output tokens.

## Validation

Compile all Python files:

```bash
python -m compileall -q .
```

Check environment support:

```bash
python check_environment.py
```
