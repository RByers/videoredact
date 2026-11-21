# Sample videos for redaction testing

Downloaded into `samples/` (gitignored). 16 clips, about 0.87 GB total. All fetched over plain HTTPS from Wikimedia Commons and Mixkit; no accounts, no logins.

Tooling note: ffmpeg and ffprobe are NOT installed on this machine, so nothing was trimmed or re-encoded and values below were read with `exiftool`. Three clips are longer than 60 s and can be trimmed once ffmpeg exists. Per-clip claims about what is visible (readable plates, faces) are inferred from titles and descriptions and were not checked by eye. They need a quick visual check before use. Frame-rate constancy (VFR) was not verified.

Wikimedia files are uploaded to Commons, which only accepts open formats (WebM, Ogg), so the set is VP8/VP9/AV1/Theora plus H.264 from Mixkit.

## Clips

Commons base URL: `https://upload.wikimedia.org/wikipedia/commons/`. License as stated on each file page (verify per file page before redistribution).

| File | Source | License | Dur | Res | fps | Codec | Hard cases |
|---|---|---|---|---|---|---|---|
| dashcam_urban_1080p.ogv | Commons `e/ea/Dashcam_Recording_(urban).ogv` | CC0 | about 2 min (header says approx) | 1920x1080 | 30 | Theora + Vorbis | Moving dashcam in town, plates of cars ahead/oncoming, pedestrians. Non-mainstream codec (Theora) and container (Ogg). |
| dashcam_millville_1080p.webm | Commons `f/fc/Dashcam_footage_of_Millville_fatal_police_shooting.webm` | Public domain (US gov work) | 32 s | 1920x1080 | 29.97 | AV1 + Opus | Police dashcam, night/low light, parked and moving vehicles, plates, people at distance. AV1. |
| dashcam_markham_1080p.webm | Commons `f/f2/Car_driving_on_the_wrong_side_of_Donald_Cousens_Pkwy_in_Markham.webm` | Public domain | 28 s | 1920x1080 | 30 | AV1 + Opus | Moving traffic, plates ahead and oncoming, in-car view. |
| bodycam_lapd_1080p.webm | Commons `7/7d/Bodycam_Shows_LAPD_Cops_Shooting_Car_Theft_Suspect_Who_Pointed_a_Gun_at_Them.webm` | Public domain | 5 min 47 s (trim) | 1920x1080 | 29.97 | VP9 + Opus | Body-cam: shaky handheld, fast motion, faces turned away or occluded, night, vehicle plates. Contains violent content. |
| crowd_protest_aberfeldy_4k.webm | Commons `2/22/Palestine_protest_in_Aberfeldy.webm` | CC0 | 11.9 s | 3840x2160 | 60 | VP9, no audio | 4K and 60 fps in one clip. Many small faces, group of moving people, occlusion by signs/flags. |
| crowd_tessa_demo_720p.webm | Commons `f/f7/Tessa_Store_Bededag_protest_demonstration.webm` | CC BY-SA 4.0 | 8.3 s | 1280x720 | 30 | VP9, no audio | Dense crowd, many frontal faces, signs. |
| portrait_nyc_protest_1080x1920.webm | Commons `7/7e/Jan_8_2026_NYC_anti-ICE_protest_1.webm` | CC0 | 14.3 s | 1080x1920 (portrait) | 30 | VP9 + Opus | Phone portrait, handheld shake, street crowd, faces entering/leaving. Natively portrait; NO rotation tag (checked). |
| portrait_krakow_protest_608x1080.webm | Commons `e/e9/020201025_Protest_against_abortion_restriction_in_Krak%C3%B3w%2C_October_2020.webm` | CC BY-SA 4.0 | 14.8 s | coded 1920x1080, display 608x1080 | 25 | VP8 + Vorbis | Display size differs from coded size (Matroska DisplayWidth): a geometry trap for decoders that ignore display aspect. Crowd, faces, banners with text. |
| interview_mabille_720p.webm | Commons `8/83/Bernard_Mabille_-_Interview_par_Marc_Delomez.webm` | CC BY-SA 3.0 | 5 min 13 s (trim) | 1280x720 | 25 | VP8 + Vorbis | Interview / talking head, single static face, speech audio (audio is not redacted). |
| mixkit_4401.mp4 | `https://assets.mixkit.co/videos/4401/4401-1080.mp4` (Crowds of people cross a street junction) | Mixkit Free License | 19.8 s | 1920x1080 | 30 | H.264 | Street crowd, many small distant faces, crossing paths, vehicles. Has CreateDate tag only (no GPS). |
| mixkit_4437.mp4 | `https://assets.mixkit.co/videos/4437/4437-1080.mp4` (People walking in the street in Japan) | Mixkit Free License | 37 s | 1920x1080 | 25 | H.264 | Pedestrians in and out of frame, occlusion, small faces. |
| mixkit_4332.mp4 | `https://assets.mixkit.co/videos/4332/4332-1080.mp4` (Times Square during a rainy night) | Mixkit Free License | 19.9 s | 1920x1080 | 30 | H.264 | Low light/night, rain, umbrellas occluding faces, glare, signage text. |
| mixkit_2037.mp4 | `https://assets.mixkit.co/videos/2037/2037-1080.mp4` (parking category) | Mixkit Free License | 18.1 s | 1920x1080 | 23.976 | H.264 | Parking/vehicle scene for plates (static camera); not visually checked. |
| mixkit_1599.mp4 | `https://assets.mixkit.co/videos/1599/1599-1080.mp4` (traffic category) | Mixkit Free License | 16 s | 1080x1920 (portrait) | 23.976 | H.264 | Portrait traffic, vehicles/plates possible; not visually checked. Rotation tag is 0. |
| mixkit_4834.mp4 | `https://assets.mixkit.co/videos/4834/4834-1080.mp4` (Therapist in his office talking to the camera) | Mixkit Free License | 15.1 s | 1920x1080 | 29.97 | H.264 | Clean talking-head, indoor, single face, likely documents/desk items. |
| mixkit_42323.mp4 | `https://assets.mixkit.co/videos/42323/42323-1080.mp4` (Portrait of an influencer talking to the camera) | Mixkit Free License | 16.9 s | 1080x1920 (portrait) | 23.976 | H.264 | Portrait selfie-style talking head, close face. |

Mixkit license (https://mixkit.co/license/): free for commercial and non-commercial use, no attribution required; redistribution of the raw files as a collection is restricted, so keep these in the gitignored `samples/` directory and do not commit them.

Note: the Mixkit 1080p downloads are large for their duration (2.5-3.2 MB/s), so they dominate the size.

## Coverage achieved

- Multiple moving faces, crowds, entering/leaving, occlusion, small distant faces: Aberfeldy, Tessa, NYC, Krakow, mixkit 4401/4437.
- Low light: Times Square rain night, Millville dashcam, bodycam.
- Dashcam/street with plates, moving: dashcam_urban, markham, millville, bodycam. Static/parking: mixkit_2037 (unverified).
- Handheld shaky: NYC, Krakow, bodycam.
- Interview/talking head: Mabille, mixkit 4834, mixkit 42323.
- Portrait: NYC, mixkit 1599, mixkit 42323, Krakow (display-aspect variant).
- 4K: Aberfeldy. 60 fps: Aberfeldy. Multiple codecs: VP8, VP9, AV1, Theora, H.264.

## Gaps (owner may need to supply, or we synthesize with ffmpeg later)

- HEVC: nothing found. Commons only hosts open formats; Pexels and Pixabay return 403 to non-browser clients (not bypassed); Internet Archive HEVC items had unreliable or doubtful license metadata (mostly re-uploaded commercial content), so none were taken. Synthesize with `ffmpeg -c:v libx265` from an existing clip.
- Real phone rotation metadata (MP4/MOV `rotate`/display matrix): none of the portrait clips carry it (all natively portrait or Rotation 0). Synthesize with `ffmpeg -display_rotation` or `-metadata:s:v rotate=90 -c copy`. Real iPhone/Android clips from the owner would be better.
- Variable frame rate: not verified in any clip; likely some phone-originated WebM are VFR. Synthesize with `setpts` / `-vsync vfr` and dropped frames.
- Embedded GPS/creation tags: only Mixkit CreateDate tags. Real GPS (iPhone `com.apple.quicktime.location.ISO6709`, GoPro/dashcam GPMF or NMEA tracks) not found; synthesize with `-metadata location=...`, and ideally the owner supplies one real GoPro/phone/dashcam file.
- Multiple audio and subtitle streams: none found with a clear free license. Synthesize with ffmpeg muxing extra audio tracks and SRT/mov_text subtitle tracks.
- Screen or document visible in frame: nothing confirmed. Possibly present in the interview/therapist clips; not verified. Owner may supply screen recordings with text.
- Readable license plates are unverified (no frame extraction possible without ffmpeg). Check visually; plates in the Commons dashcam clips are likely but low-resolution at distance.
- Interlaced footage, anamorphic/non-square pixels, HDR, and very low resolution were not sought.
- Clips over 60 s (dashcam_urban, bodycam, interview) were not trimmed because ffmpeg is missing.

## Public ground-truth datasets for later quantitative recall

Details below are from memory of the dataset pages; confirm license and access terms before use. Nothing was downloaded.

| Name | URL | License/access | Size | Annotations |
|---|---|---|---|---|
| WIDER FACE | http://shuoyang1213.me/WIDERFACE/ | Non-commercial research, free download | 32,203 images, 393,703 faces | Face boxes plus blur/occlusion/pose/illumination attributes. Images only, good for small/occluded face recall. |
| MOT17 / MOT20 (MOTChallenge) | https://motchallenge.net/ | CC BY-NC-SA 3.0 | MOT17 about 5 GB, MOT20 about 5 GB | Video sequences with per-frame pedestrian boxes and track IDs (no face boxes). Useful for track continuity and crowd density. |
| 300-VW | https://ibug.doc.ic.ac.uk/resources/300-VW/ | Academic, request/agreement | 114 videos, about 218k frames | 68-point face landmarks per frame in video (derive face boxes). |
| YouTube Faces DB | https://www.cs.tau.ac.il/~wolf/ytfaces/ | Research use, request/agreement | 3,425 videos, 1,595 identities | Per-video identity and face boxes. |
| ChokePoint | http://arma.sourceforge.net/chokepoint/ | CC BY-NC-SA 4.0 | 48 video sequences, 64,204 frames | Portal cameras with faces entering/leaving; eye positions annotated. |
| CCPD | https://github.com/detectRecog/CCPD | MIT (code); images from Chinese parking lot | about 290k images | Plate boxes, 4 corners, plate text. Images only, not video. |
| UFPR-ALPR | https://web.inf.ufpr.br/vri/databases/ufpr-alpr/ | Academic, request form | 4,500 images from 150 vehicles in video | Plate corners, text, vehicle boxes. Moving camera and moving vehicles. |
| Open Images V7 | https://storage.googleapis.com/openimages/web/index.html | Annotations CC BY 4.0, images mostly CC BY 2.0 | Large, can download per class | Classes include "Vehicle registration plate" and "Human face" boxes. Images only. |
| BDD100K | https://doc.bdd100k.com/ | Labels BSD-3; videos non-commercial under BDD terms | 100k videos (40 s each) | Vehicle and pedestrian boxes and tracks; plates and faces not annotated but good for dashcam realism. |
| UA-DETRAC | https://detrac-db.rit.albany.edu/ | Academic, request | 10 hours, 140k frames | Vehicle boxes/tracks in traffic video (plates not annotated). |

Practical suggestion: for recall measurement of video redaction, no single public set has per-frame plate and face boxes in video. Combine WIDER FACE and 300-VW/ChokePoint (faces), CCPD/UFPR-ALPR (plates), and add a small manually labelled subset of the clips above.
