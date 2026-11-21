# Prototype: render -> verify stage (de-risking)

Code: `prototypes/render_verify/` (README there). Prototype quality, not production. Everything below tagged
**[measured]** was run on this M1/16 GB (shared with other users' processes, so fps are +-15% noisy; 200-360 frame
clips); **[opinion]** is judgement. Inputs (`make_inputs.sh`): a) H.264+AAC with 90° display matrix, b) truly VFR
(random gaps, 153 frames over 8 s, avg 19.2 fps), c) HEVC Main10 bt2020/PQ MOV, d) metadata kitchen sink (location,
make/model, creation_time, title/artist/comment, chapter, mov_text subtitle, 2nd audio, tmcd timecode, data track),
e) 4K60 HLG, f) B-frames + 2.5 s start offset. The sample clips have no audio, so a/c/d/f use synthetic sine audio.

## 1. Results: renderer A (PyAV) on all inputs, libx264 crf18 (c: libx265), verify.py default thresholds [measured]
| Input | frames src/out | max PTS diff | boxes uncovered | outside-box luma PSNR min | fps | out MB | verify |
|---|---|---|---|---|---|---|---|
| a rot90 (1080x1920 out) | 240/240 | 0 | 0/706 | 49.4 dB | 65 | 3.2 | PASS |
| b VFR | 153/153 | 0 (exact, 1/15360 tb) | 0/450 | 40.0 | 32 | 18 | PASS |
| c HEVC10 PQ (libx265 / hevc_vt) | 180/180 | 0 | 0/529 | 44 / 42 | 8 / 160 | 6.4 / 9.3 | PASS |
| d metadata sink | 240/240 | 0 | 0/706 | 50.0 | 81 | 2.6 | PASS (audit clean) |
| e 4K60 HLG | 360/360 | 0 | 0/1059 | 39.6 | 14 | 34 | PASS (colour tags kept) |
| f B-frames+2.5 s start | 200/200 | 0 (start 2.5 kept) | 0/588 | 45.7 | 22 | 8.6 | PASS |

## 2. Implementation comparison [measured]
| Aspect | A: PyAV decode/draw/encode | B1: Python draw -> raw pipe -> ffmpeg | B2: ffmpeg-only drawbox script |
|---|---|---|---|
| Frame-exact boxes | yes (index = decode counter) | yes | yes (`enable=between(n,a,b)`, 450-700 filters ran fine; script 45 KB) |
| VFR PTS | **exact** (frame.pts reused, tb kept) | **lost**: pts regenerated from nominal fps, max error 0.21 s on b; needs side channel + packet remux | exact only with `-enc_time_base demux`; default snaps to frame grid (4 ms error, 140/153 frames differ) |
| Start offset / edit list | preserved (2.5 s) | lost | ffmpeg shifts start to ~0 (23 ms B-delay), verify flags it |
| Shapes / styles | any (numpy) | any | boxes only, solid only |
| Colour tags | copied from decoder ctx, verified incl. HLG, PQ/bt2020 | **dropped** (rawvideo is untagged; must re-pass flags) | kept by ffmpeg |
| Hygiene defaults | clean after SEI strip | `encoder=Lavc libx264` stream tag survives `-fflags +bitexact`; needs `-metadata:s:v encoder=` | same as B1 |
| VideoToolbox | yes (PyAV 19 bundles h264/hevc_videotoolbox, libx264, libx265, aac) | yes | yes |
| Speed 1080p libx264 | 27.9 fps | 34.7 (encode in other process) | ~37 |
**Recommendation: A (PyAV)** as the renderer; B2 is a useful independent cross-check renderer for CFR clips (it also
passed verify on a/b with the flags above), B1 only if PyAV encode is a bottleneck (it is not: Python draw ceiling ~150 fps at 1080p, ~48 fps at 4K).

## 3. Encoders: speed / size / quality [measured, A unless noted]
| Res | Encoder | fps | MB (200 f 1080p / 122 f 4K) | outside-box PSNR min |
|---|---|---|---|---|
| 1080p25 | libx264 crf18 medium | 28 | 8.5 | 45.7 dB |
| 1080p25 | h264_videotoolbox 12 Mb/s | 156 | 12.2 | 44.9 |
| 1080p25 | hevc_videotoolbox 12 Mb/s | 154 | 12.3 | 45.8 |
| 1080p25 | libx265 crf18 fast | 20 | 6.5 | 45.1 |
| 1080p25 | pipe + hevc_videotoolbox | 154 | 12.3 | 45.8 |
| 4K60 | libx264 crf18 medium | 15 | 12.1 | 43.5 |
| 4K60 | libx264 crf18 veryfast | 36 | 10.9 | 40.9 |
| 4K60 | h264_videotoolbox 40 Mb/s | 49 | 11.8 | 35.4 |
| 4K60 | hevc_videotoolbox 30 Mb/s | 46 | 10.0 | 35.2 |
VT is 5-10x faster than libx264/x265 but at these bitrates 4K PSNR was ~8 dB lower (b-rate/rate-control is fixed bitrate, not CRF). [opinion] default: hevc_videotoolbox
(bitrate scaled to resolution, e.g. 15 Mb/s 1080p, 40+ Mb/s 4K60) for speed, libx264 crf16-18 as "archival" option. 4K60 realtime (>=60 fps) is not reached by any option; ~0.8x with VT.

## 4. Rotation, HDR, audio, VFR
- **Rotation: bake into pixels, write no display matrix** [recommendation; measured feasibility]. np.rot90 on Y/U/V planes
  (k = rotation/90, same direction as ffmpeg autorotate) gave 49 dB PSNR vs the ffmpeg-autorotated source and a 1080x1920 output
  with no side data. Reasons: boxes are display-space, the audit sees no matrix, tag-ignoring tools show it correctly. Only 0/90/180/270
  handled; arbitrary angles and flips (display matrix with mirroring) are not (open item).
- **10-bit/HDR: preserve works** [measured]: yuv420p10le fill in the YUV domain (black = 64/512, tolerance x4), HEVC Main10 via
  hevc_videotoolbox (needs `p010le` pixel format, not yuv420p10le; `codec_tag=hvc1`) or libx265; PQ/bt2020nc tags
  copied and verified; HLG bt2020 8-bit 4K tags kept. Not done: tone-mapping (only needed for proxies), Dolby Vision RPU
  (dropped by re-encode), HDR10 static metadata (see risks).
- **Audio** [measured: mute; opinion: rest]. Options: drop (zero leak, loses evidence value), re-encode with mute ranges (implemented:
  decode, zero samples by timestamp, AAC; RMS in muted range exactly 0, unmuted level unchanged after keeping source layout;
  forcing mono->stereo cost -3 dB), stream copy. [opinion] never copy: it cannot honour mute ranges, carries original
  encoder delay/priming, track metadata and any in-band payload through untouched, and breaks "nothing from the original bitstream survives". I did not measure
  what a copied AAC stream leaks; the speech itself is the larger identification channel regardless. Re-encode shifted audio start by ~21 ms (AAC priming; sample-accurate sync not verified).
- **VFR** [measured]: A keeps `frame.pts` and the source time base per frame: 0 s difference on b (irregular), f (B-frames, offset).
  Pitfalls: ffmpeg CLI snaps pts to the 1/fps grid unless `-enc_time_base demux`; raw pipe loses pts; mp4 muxer may change last-frame
  duration (container duration +19 ms on b), so verify compares per-frame pts, warns on duration.

## 5. Output hygiene [measured]
Recipe in `render.py` (A): new MP4 from scratch, 1 video + <=1 AAC audio, container opts `fflags=+bitexact`, `movflags=+faststart`,
encoder `flags=+bitexact`, no metadata copied, rotation baked, **SEI stripped** with a `filter_units` bitstream filter.
Audit of input (d) output (ffprobe + `exiftool -a -G1`): 2 streams only; format tags only `major_brand=isom, minor_version=512,
compatible_brands`; stream tags only `language=und`, `handler_name=VideoHandler|SoundHandler`; no chapters/programs/side data/attached_pic/tmcd/data/subtitle;
all dates `0000:00:00 00:00:00` (QuickTime epoch 0, so creation_time is effectively a fixed constant, not removable to "absent");
exiftool `HandlerVendorID: Apple` is a fixed muxer constant, not from the source. Zero hits for any source tag value, filename, GPS pattern, `Lavf/Lavc/x264/x265` in raw bytes.
Source (d) had 218 exiftool lines. Residuals worth knowing: (1) **x264 writes a version+settings SEI (~1 KB "x264 - core 165 ... options") that `no-info`/`info=0` did NOT remove in this build**; PyAV key must be `x264-params` (underscore key is silently ignored); removed only by the SEI-NAL bsf. (2) The
`ftyp` brands/ minor_version are fixed muxer values. (3) My synthetic cover-art did not become an `attached_pic` stream in d (ffmpeg mapped it as a data track), so attached-thumbnail removal is covered only by the whitelist logic, not by a real case. (4) Stream order is audio-first (cosmetic).

## 6. Verification design (`verify.py`) [measured]
Independent: source frames/pts come from the ffmpeg/ffprobe CLI (autorotate, passthrough), output re-decoded with PyAV, no render.py code used.
(i) frame count + per-frame pts equality (tolerance 0.5 ms) + strictly increasing + plan indices in range; start/duration warn.
(ii) coverage: per planned box, fill colour = median of strict interior (box minus 4 px ring), flatness within tol (10/255, x4 for 10-bit), chroma
samples fully inside the box checked at 3x tol; fails if >0.5% interior pixels exceed tol or any exceed 4x tol. Non-solid styles: Laplacian correlation with source <0.3 (weak heuristic).
(iii) outside boxes (dilated 24 px) luma PSNR vs source >= 28 dB per frame (observed 35-50 dB).
(iv) whitelist audit: exactly 1 video (+<=1 audio if allowed), no other stream types, no attached_pic/chapters/programs/side data, tag whitelist, exiftool forbidden-key regex
and zero-date check, raw byte scan for encoder signatures, GPS patterns and every source tag value/filename; colour tags equal source (warn).
Cost: ~7 s per 240-frame 1080p clip (about 35 fps, source decode in parallel).
**Edge bleed / alignment** (measured, luma deviation > tol inside a box, by distance from box edge): 1080p crf18: depth 0: 155-1943 px,
1: 32-850, 2: 10-299, 3: 3-110, 4-8: a handful, max 13 px (1 pixel, d). 4K: up to depth 7. 10-bit x265: deviations up to 74/1023.
Chroma (4:2:0) is the reason the renderer widens boxes outward to even coordinates; verify tests chroma only on samples fully inside the planned box.
[opinion] pad planned boxes by >=8 px beyond what detection needs and judge coverage on the interior with a 4 px margin; ring
pixels within 1-2 px of the edge differ by ringing, not by leaked source content (the box is painted before encoding, so bleed can only blend neighbouring pixels in).
Limitation: a fill-colour test cannot flag a dropped box over a region that is already near-black (also not a leak).

## 7. Fault injection (`faults.py`, baseline a_rot90) [measured]: all caught, clean baseline passes
| Fault | Caught by |
|---|---|
| plan shifted +1 frame | coverage (680/706 boxes uncovered) and PSNR (21-27 dB) |
| one box dropped, 1 frame | coverage (1/706, 2194 bad px) |
| metadata left in (GPS/title/artist/comment/chapter/timecode/encoder) | stream/tag whitelist, chapters, raw bytes |
| only a `Lavf` encoder tag added | format-tag whitelist, exiftool, raw bytes |
| extra subtitle stream kept | stream whitelist |
| one frame missing | frame count, plan index range, coverage, PSNR |
| timestamps +10 ms from frame 100 | per-frame pts compare |
| rotation tag re-added | side-data check, exiftool Rotation |
| content delayed 1 frame, same count | coverage (676/706) and PSNR |

## 8. Surprises / API limits [measured]
- PyAV: **all streams must be added before the first `mux()`**; adding the audio stream later segfaults (rc 139) in `av.codec.context`. Also set `stream.time_base` or mux raises "Cannot rebase to zero time".
- PyAV decode never rotates (`frame.rotation` exists but pixels are untouched); `frame.planes` have padded strides, so copy per row.
- hevc_videotoolbox Main10 rejects yuv420p10le; use p010le (reformat in-loop, still passed verify). Tag hvc1 via `codec_tag`.
- ffmpeg 9.x: `-filter_script:v` is gone (use `-/vf file`); stream `encoder` tag survives bitexact on the CLI path.
- importing cv2 beside PyAV prints duplicate-libavdevice ObjC warnings; avoided by doing the blur upsample in numpy.
- Audio re-encode: keep source layout (mono->stereo upmix = -3 dB).

## 9. Risks / open questions
1. Stripping every SEI NAL also drops HDR10 mastering-display/MaxCLL (HEVC prefix SEI 39). Need a selective strip (x264 user-data SEI only) or re-inject HDR metadata. Unsolved.
2. Fixed fill colour: black passes tests but a dark real scene weakens the "dropped box" detection; consider an unusual-but-valid fill (e.g. magenta-ish constant) for auditability. Opinion.
3. Pixelate/blur is implemented as <=4x4 cells x 3 bits (irreversible by construction); its verifier is only a heuristic.
4. VT bitrate rate control gave lower PSNR at 4K; needs a quality-per-bitrate sweep before choosing defaults.
5. Not covered: interlaced/anamorphic/4:2:2/4:4:4 (code reformats to 4:2:0), full-range yuvj (fill levels handled, untested), multi-view MV-HEVC, rotation by flips, audio sample-accurate sync, source frames with missing pts, A/V in other containers on output (MP4 only).
6. Frame index definition = PyAV presentation-order decode counter; must equal the detection stage's index (and ffmpeg passthrough; matched on all 6 inputs incl. B-frames/VFR). Decoder-dropped corrupt frames could desync it.
7. Verify decodes with the same libavcodec family as the renderer; a different decoder (e.g. VideoToolbox/AVFoundation) pass would be a stronger audit.
