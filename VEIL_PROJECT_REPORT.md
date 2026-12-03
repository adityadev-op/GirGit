# GirGit / VEIL Project Report

**Report date:** 2026-12-03  
**Project name:** GirGit (codebase name); **product description:** VEIL  
**License:** MIT  
**Primary interface:** Python command-line application

---

## 1. Executive summary

GirGit is a local-first file-conversion prototype that transforms confidential files into encrypted, machine-readable QR frames, assembles those frames into an MP4 video, and later recovers the original files from the video.

The process is:

1. Select up to 50 local files.
2. Package the files into a ZIP archive.
3. Encrypt the archive with AES-256-GCM.
4. Split the encrypted bytes into 400-byte blocks.
5. Add each block's index, stream identifier, and integrity digest.
6. Encode each block into a high-error-correction QR code.
7. Tile six QR codes on each 1920 x 1080 frame.
8. Repeat unique frames three times.
9. Encode the frames into H.264 video with FFmpeg.
10. Scan the resulting video, validate its data blocks, decrypt the bundle, validate the manifest, and extract the files.

The benchmarked 5 MiB stress case changed from 242 seconds and 9.06 GB using the previous OpenCV MP4V renderer to 31.208 seconds and a 306.5 MiB MP4 using the current tiled FFmpeg pipeline. That is approximately 7.8 times faster for end-to-end rendering, while exact file recovery remained correct.

---

## 2. Purpose and intended use

GirGit combines cryptography and visual encoding to hide an encrypted file bundle inside an apparently ordinary QR-frame video. It is designed for local, prototype, and controlled-sharing scenarios. It is not a production-grade covert-channel system.

The project intentionally:

- Keeps processing local.
- Uses passwords to authenticate encryption and decryption.
- Refuses unsafe archive filenames and existing extracted files.
- Verifies file contents against SHA-256 hashes in the archive manifest.
- Allows only local file paths or `file://` URLs.
- Supports local text encryption in addition to file-bundle encoding.

For public platforms such as YouTube, the video may be resized, re-encoded, softened, resized again, or have removed frame types. The project can improve redundancy, but such transcoding may still make recovery impossible. Recovery from a representative platform-transcoded copy must be tested before deployment.

---

## 3. Technology stack

| Component | Technology |
|---|---|
| Language | Python |
| Interactive CLI | Standard input and `getpass` |
| Bundle format | ZIP with DEFLATE compression |
| File encryption | AES-256-GCM |
| Key derivation | Scrypt, N=16,384, r=8, p=1 |
| Data arrays | NumPy |
| QR generation | `qrcode` 8.2 or newer |
| QR decoding | ZXing-C++ and OpenCV fallback |
| QR error correction | H-level |
| Video encoder | FFmpeg |
| Preferred hardware encoder | NVIDIA `h264_nvenc` |
| CPU fallback encoder | `libx264` |
| No-system-FFmpeg fallback | `imageio-ffmpeg` bundled binary |
| Video container | MP4 |
| Video format | 1920 x 1080, grayscale raw input, H.264/YUV420p output |
| Frame rate | 30 FPS |
| Multiprocessing | `ProcessPoolExecutor` |
| Tile decoding | Six parallel decoder tasks per frame |
| Text message encryption | AES-256-GCM through `AESGCM` |

Project dependencies are listed in [requirements.txt](/home/adityapandey/VEIL/requirements.txt):

- `cryptography>=42.0`
- `numpy>=1.26`
- `opencv-python-headless>=4.8`
- `qrcode>=8.2`
- `imageio-ffmpeg>=0.5`
- `zxing-cpp>=2.2`

---

## 4. System architecture

### 4.1 Main modules

| Module | Responsibility |
|---|---|
| [main.py](/home/adityapandey/VEIL/main.py) | Interactive encode/decode menu and progress bars |
| [file_video.py](/home/adityapandey/VEIL/file_video.py) | Bundling, encryption, QR rendering, FFmpeg encoding, frame extraction, and decryption |
| [Encryption.py](/home/adityapandey/VEIL/Encryption.py) | Text message encryption and password gate |
| [decryption.py](/home/adityapandey/VEIL/decryption.py) | Text message decryption |
| [media_steganography.py](/home/adityapandey/VEIL/media_steganography.py) | Optional direct image/video least-significant-bit embedding |
| [bench.py](/home/adityapandey/VEIL/bench.py) | Stage benchmarks and cProfile reporting |
| [check_environment.py](/home/adityapandey/VEIL/check_environment.py) | GPU, FFmpeg, encoder, and fallback detection |

### 4.2 Encoding workflow

The selected files are read and checked for:

- At least one file.
- Maximum 50 files.
- Unique filenames.
- Combined source size of no more than 1 GiB.

The files are placed in a ZIP archive with ZIP DEFLATE compression at level 6. The archive contains:

- One entry for every original file.
- `manifest.json`, containing each filename, original size, and SHA-256 digest.

The archive is encrypted using AES-GCM:

- A random 16-byte salt.
- A random 12-byte nonce.
- A 32-byte AES key derived from the passphrase by scrypt.
- Additional authenticated data: `VEIL file bundle version 1`.
- A 16-byte GCM authentication tag.

The encrypted result is prefixed with `VLB1`, followed by the salt and nonce.

### 4.3 Frame format

The encrypted data is split into 400-byte blocks. Each block is encoded into a frame packet using this binary header:

```text
>4s8sII16s
```

| Field | Size | Purpose |
|---|---:|---|
| `VLQ1` frame magic | 4 bytes | Identifies a VEIL frame |
| Stream ID | 8 bytes | Random identifier for this video |
| Block index | 4-byte unsigned integer | Block position |
| Total block count | 4-byte unsigned integer | Complete stream length |
| Block digest | 16 bytes | Truncated SHA-256 of the 400-byte block |

The packet header is followed by the encrypted block. The packet is Base64 URL-encoded before QR generation.

This project does not use a CRC32 field. The actual block integrity format uses the existing truncated SHA-256 digest above.

### 4.4 Video layout

The generated video layout is:

- Resolution: 1920 x 1080.
- Layout: 3 columns x 2 rows.
- Capacity: six QR codes per unique frame.
- QR error correction: H.
- Minimum module size: 4 pixels.
- Quiet zones: generated in each centered tile.
- Repetition: three copies of each unique frame.
- GOP/keyframe interval: 12 frames.
- Pixel format: H.264 YUV420p.

Each block occupies 400 bytes of encrypted payload, plus the frame header.

### 4.5 Rendering pipeline

1. Pack blocks into batches of four.
2. Submit batches to `ProcessPoolExecutor`.
3. Generate ordered QR matrices in parallel.
4. Preserve result order.
5. Assemble six matrices onto a reusable NumPy frame buffer.
6. Scale modules using NumPy `np.repeat`, without PIL drawing or PNG files.
7. Write each complete frame once.
8. Repeat the raw grayscale frame bytes three times to FFmpeg.
9. FFmpeg encodes the raw stream directly from `stdin`.

FFmpeg encoder priority is:

1. `h264_nvenc`, when detected and proven usable.
2. System `libx264`.
3. Bundled `libx264` or `h264_nvenc` from `imageio-ffmpeg`.

The CPU command uses:

```text
-c:v libx264 -preset veryfast -crf 18 -pix_fmt yuv420p -g 12
```

The NVENC command uses a low-latency NVENC preset and CQ 18.

### 4.6 Decoding workflow

The decoder:

1. Opens the MP4 with OpenCV.
2. Reads each frame.
3. Compares resampled frame signatures to skip adjacent or perceptually duplicate repeats.
4. Crops the frame into six fixed tile positions.
5. Decodes tiles in parallel with ZXing-C++.
6. Uses OpenCV QR decoding as a fallback.
7. Decodes duplicate QR frames as needed.
8. Validates the frame stream identifier and block count.
9. Deduplicates blocks by block index.
10. Reports missing or conflicting blocks.
11. Reassembles the encrypted bytes in index order.
12. Derives the same AES key from the password and salt.
13. Verifies the GCM authentication tag.
14. Opens and validates the ZIP archive.
15. Checks every manifest name and SHA-256 digest.
16. Writes files to the requested output directory.

The default extraction directory is `/home/adityapandey/Downloads/decryptedmaterial`, unless `GIRGIT_DECRYPTED_DIRECTORY` is configured or the user supplies another directory.

---

## 5. Benchmark setup

Benchmarks are run with [bench.py](/home/adityapandey/VEIL/bench.py).

Commands:

```bash
python bench.py
python bench.py --test-size 500KB
python bench.py --stress
python check_environment.py
```

The default benchmark uses 500 KB of realistic repeated text. The stress benchmark uses 5 MiB of random, incompressible data. Random data is used for stress testing because it prevents ZIP compression from unrealistically reducing the payload.

The benchmark separately reports:

- Bundle/compression stage.
- Encryption stage.
- Block splitting stage.
- QR matrix generation.
- Frame assembly.
- FFmpeg write/encode stage.
- Full encode time.
- Decode and roundtrip time.
- Video frame count.
- Video duration.
- MP4 output size.
- Exact input/output file equality.
- cProfile top 10 QR-generation functions.

---

## 6. Benchmark results

### 6.1 Realistic 500 KB benchmark

The final 500 KB benchmark generated a highly compressible repeated-text file.

| Measurement | Result |
|---|---:|
| Source file | 512,000 bytes = 500.0 KiB |
| ZIP archive | 2,460 bytes = 2.40 KiB |
| Encrypted payload | 2,508 bytes = 2.45 KiB |
| QR data blocks | 7 |
| Unique frames | 2 |
| Output frames, with repetition | 6 |
| Video duration | 0.20 seconds |
| MP4 output | 145,929 bytes = 142.51 KiB |
| Bundling/compression | 0.002 s |
| Encryption | 0.037 s |
| Block splitting | 0.000 s |
| QR matrix generation | 0.143 s for 7 blocks |
| Frame assembly | 0.002 s for 2 frames |
| Video write/encode | 0.115 s for 6 frames |
| Full encode | 0.137 s |
| Decode and roundtrip | 0.122 s |
| Exact file recovery | PASS |

The 500 KB source compressed to a 2.40 KiB archive, reducing the source by approximately 208 times before encryption. The final MP4 was 142.51 KiB, or approximately 0.286 times the source size, because the source was exceptionally compressible.

This benchmark is useful for demonstrating compression and roundtrip behavior, but it is not representative of a random PDF, image, or encrypted archive.

### 6.2 5 MiB incompressible stress benchmark

The stress test used 5 MiB of random data.

| Measurement | Result |
|---|---:|
| Source file | 5,242,880 bytes = 5 MiB |
| ZIP archive | 5,244,811 bytes = 5.002 MiB |
| Encrypted payload | 5,244,859 bytes = 5.002 MiB |
| QR data blocks | 13,113 |
| Unique frames | 2,186 |
| Repeated output frames | 6,558 |
| Video duration | 218.60 seconds |
| MP4 output | 321,355,685 bytes = 306.50 MiB |
| Bundling/compression | 0.081 s |
| Encryption | 0.038 s |
| Block splitting | 0.002 s |
| QR matrix generation | 0.259 s for 12 sampled blocks |
| Full-run QR estimate | 282.704 s |
| Frame assembly estimate | 1.824 s |
| Video write/encode | 11.342 s for 6,558 frames |
| Full encode | 31.208 s |
| Decode and roundtrip | 41.713 s |
| Exact file recovery | PASS |

The final benchmark output is 321.36 MB decimal, or 306.50 MiB binary.

**Conversion ratio:**

```text
321,355,685 bytes output / 5,242,880 bytes source
= approximately 61.29 times by byte count
= approximately 61.30 MB of video per 1 MB of source
```

Rounded to MiB:

```text
306.50 MiB output / 5.00 MiB source
= approximately 61.3 times
= 61.3 MiB MP4 per 1 MiB source
```

The ratio is large because each 400-byte encrypted block requires QR framing and six blocks share a 1920 x 1080 frame. Unique frames are also repeated three times, producing approximately 218.6 seconds of 30 FPS video.

### 6.3 Before/after performance

The prior MP4V implementation used 1280 x 720 frames, one QR code per frame, three repeats, and OpenCV `VideoWriter`.

| Metric | Previous MP4V implementation | Current tiled FFmpeg implementation |
|---|---:|---:|
| 5 MiB source | 5 MiB | 5 MiB |
| QR codes per frame | 1 | 6 |
| Frame resolution | 1280 x 720 | 1920 x 1080 |
| QR error correction | H | H |
| Video writer | OpenCV MP4V | FFmpeg raw-video stdin |
| Repeated frames | OpenCV regenerated/wrote | Raw frame bytes reused |
| 5 MiB recorded render time | 242 s | 31.208 s |
| 5 MiB MP4 size | 9.06 GB | 306.5 MiB |
| Full 500 KB encode | Not isolated | 0.137 s |
| Exact recovery | PASS | PASS |

For the 5 MiB stress case:

```text
Speed improvement = 242 / 31.208
                   = approximately 7.75x

Encode time reduction = 210.792 s
                      = approximately 87.1 percent

Output size reduction = 9.06 GB / 306.5 MiB
                      = approximately 29.4x smaller
```

The 9.06 GB previous value and 242-second result are historical measurements supplied with the project context. The same final benchmark conditions and hardware should be used for exact future comparisons.

---

## 7. Profiling findings

The cProfile sample for the final implementation showed that QR generation remains the dominant full-pipeline CPU cost. The top cumulative functions were:

1. `_make_qr_matrices`
2. `qrcode.main.make`
3. `qrcode.main.makeImpl`
4. `qrcode.util.create_bytes`
5. `qrcode.util.map_data`
6. `qrcode.util.write`
7. `qrcode.base.BaseMenu / modulo helpers`
8. `qrcode.util.put`
9. `qrcode.util.put_bit`

The measured QR matrix cost was approximately 21 ms per block in the sampled 500 KB and 5 MiB runs.

The estimated full QR cost for 13,113 blocks was approximately 282.7 seconds, but the parallel full encode completed in 31.208 seconds. This difference demonstrates why isolated QR cost must not be interpreted as wall-clock QR time: the ProcessPoolExecutor and batching overlap work across multiple CPU workers.

The frame assembly stage was not the main bottleneck. It took approximately 0.002 seconds for two sampled frames.

The isolated FFmpeg write stage was approximately 11.342 seconds for 6,558 repeated 1920 x 1080 grayscale frames.

---

## 8. Performance optimizations implemented

### 8.1 Tiled QR frames

Six 400-byte data packets are placed on a 1920 x 1080 frame instead of one QR code on a 1280 x 720 frame. This reduces the number of unique frames by a factor of six, subject to block-count padding.

### 8.2 Batch multiprocessing

Workers receive batches of four Base64/packet byte strings rather than large Python objects. Results are submitted, consumed, and written in order.

### 8.3 NumPy-only frame assembly

QR matrices are converted to NumPy arrays and enlarged with `np.repeat`. The frame buffer is allocated once and reused. The implementation no longer uses per-pixel `putpixel` or `ImageDraw.rectangle` loops.

### 8.4 Raw-frame FFmpeg pipe

Frames are written directly to FFmpeg over `stdin` as raw grayscale bytes. PNG files are not written to disk. This avoids disk I/O and the cost of creating independent OpenCV MP4V frames.

### 8.5 Raw-frame repetition

Each unique tiled frame is written to FFmpeg three times. The QR matrix and pixel canvas are not rebuilt for repeated frames.

### 8.6 H.264 output

The final pipeline uses CRF 18 H.264 with `veryfast` CPU encoding or NVENC when usable. It also sets YUV420p and a GOP of 12, improving YouTube-compatible playback while preserving compact output.

### 8.7 Decoder duplicate skipping

The decoder skips frame copies and adjacent near-identities during scanning. It also deduplicates recovered blocks by index, preventing repeated frames from creating duplicate data.

### 8.8 Robust QR decoding

ZXing-C++ is used to decode the fixed QR tiles. OpenCV remains available as a fallback.

---

## 9. Hardware and environment

The benchmarked environment reported:

- OpenCV 5.1.0.
- NumPy 2.5.5.
- Cryptography 50.0.2.
- 16 visible CPUs.
- No usable NVENC encoder in the benchmark shell.
- The bundled FFmpeg binary was selected.
- The selected encoder was `libx264`.
- `nvidia-smi` was not usable for hardware testing in the benchmark shell.

The current encoder selection code will prefer `h264_nvenc` in a system where:

- NVIDIA FFmpeg support exists.
- `nvidia-smi`/GPU access works.
- The encoder probe succeeds.

On Fedora with an RTX 4050 laptop GPU, the intended order is:

1. NVENC.
2. System libx264.
3. Bundled imageio-ffmpeg libx264.

NVENC acceleration was not verified in this benchmark environment.

---

## 10. Security properties

### Text encryption

Text payload encryption uses:

- AES-256-GCM.
- A 16-byte random salt.
- A 12-byte nonce.
- Scrypt key derivation.
- `VL02` as the additional authenticated data.

Wrong passwords or modified ciphertext fail GCM authentication.

### File-bundle encryption

File bundles use:

- AES-256-GCM.
- A 16-byte random salt.
- A 12-byte nonce.
- Scrypt key derivation.
- `VEIL file bundle version 1` as additional authenticated data.

AES-GCM provides confidentiality and integrity. Scrypt limits low-cost password guessing, but the configured password must still have strong entropy.

### Archive integrity

Recovered files are checked against:

- ZIP structure.
- Maximum file count.
- Maximum source size.
- Manifest format.
- Safe filenames.
- Manifest size.
- Per-file SHA-256 digest.

The extractor refuses to overwrite existing files.

### Security limitations

- The QR video is a local-data carrier, not a production secure communication protocol.
- The `.env` password is a gate credential and must be kept private.
- A weak passphrase reduces resistance to offline guessing.
- A QR video can reveal that it contains a GirGit data stream.
- QR visual encoding does not add confidentiality; encryption does.
- QR H-level redundancy does not guarantee recovery after aggressive YouTube transcoding.

---

## 11. Input and output limits

| Limit | Value |
|---|---:|
| Maximum source files | 50 |
| Maximum combined source size | 1 GiB |
| Maximum archive size | 1 GiB plus 128 KiB |
| Encrypted block size | 400 bytes |
| QR layout | 3 x 2 |
| Frame resolution | 1920 x 1080 |
| Frame rate | 30 FPS |
| Minimum QR module size | 4 pixels |
| Frame repeat count | 3 |
| Text payload limit | 65,536 bytes |
| Default extraction directory | `/home/adityapandey/Downloads/decryptedmaterial` |

---

## 12. Format stability

The implementation preserves:

- AES-GCM and scrypt parameters.
- Bundle magic `VLB1`.
- Frame magic `VLQ1`.
- Frame header structure.
- Stream ID and block index fields.
- Truncated SHA-256 block digest.
- 400-byte block size.
- QR H-level error correction.
- 4-pixel or larger module scaling.

Changing block size or frame header format requires a synchronized encoder/decoder update and new roundtrip tests.

---

## 13. Verification performed

The following checks passed in the implementation environment:

- 500 KB realistic-data encode/decode exact file roundtrip.
- 5 MiB random-data encode/decode exact file roundtrip.
- Manifest and archive validation.
- Python module syntax compilation.
- `python -m pip check`.
- FFmpeg encoder detection.
- imageio-ffmpeg fallback availability.
- Raw-frame FFmpeg encoding.
- Six-tile QR frame decoding.
- Duplicate-frame skipping and block deduplication.

The following remain unverified:

- Real NVIDIA RTX 4050 NVENC performance.
- YouTube upload/transcoding recovery.
- Aggressive social-media resizing and re-encoding.
- Extremely low-resolution phone uploads.
- A full 1 GiB end-to-end stress run.

---

## 14. Recommended future work

1. Run an actual RTX 4050 benchmark and record NVENC versus libx264.
2. Upload a low-size test video to YouTube and download the transcoded copy.
3. Add a full YouTube-transcoding roundtrip test.
4. Use Reed-Solomon or a stronger outer FEC layer for YouTube durability.
5. Record real values for all 1 GiB input tiers.
6. Add automated tests for frame-header parsing and archive integrity.
7. Add a machine-readable benchmark JSON output.
8. Add GPU memory and CPU utilization measurements.
9. Add adaptive module sizing for platform transcoding.
10. Reconsider lossless frame repeats after platform testing.

---

## 15. Conclusion

GirGit converts a normal file bundle into a compressed archive, an encrypted payload, QR matrices, tiled 1080p video frames, and a final H.264 MP4. The latest pipeline reduced the measured 5 MiB stress benchmark from 242 seconds and 9.06 GB to 31.208 seconds and 306.5 MiB while preserving exact file recovery.

The dominant remaining work is not cryptography or NumPy frame assembly. It is QR matrix generation and platform-transcoding durability. Before production use, the 1920 x 1080 QR layout must be validated with real YouTube compression and an RTX 4050 NVENC environment.
