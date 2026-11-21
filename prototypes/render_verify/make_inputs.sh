#!/bin/bash
# Synthesize nasty test inputs (a-f) from samples. Output: $W/in
V=/Users/rbagent/code/videoredact; F=$V/vendor/bin/ffmpeg; S=$V/samples; W=$V/work/proto-render/in
mkdir -p $W; cd $W
q=(-hide_banner -loglevel error -y)
# a: rotation display matrix 90 + AAC
$F "${q[@]}" -t 8 -i $S/mixkit_4834.mp4 -f lavfi -t 8 -i "sine=frequency=440" -c:v libx264 -crf 20 -c:a aac a_tmp.mp4
$F "${q[@]}" -display_rotation 90 -i a_tmp.mp4 -c copy a_rot90.mp4; rm a_tmp.mp4
# b: truly VFR: random frame drops keep original (gappy) PTS + sub-frame jitter (non-multiples of 1/30)
$F "${q[@]}" -t 8 -i $S/mixkit_4401.mp4 -vf "select='lt(mod(n,30),12)+gt(random(1),0.6)',setpts=PTS+0.004*sin(N*1.7)/TB" -fps_mode passthrough -enc_time_base 1/90000 -c:v libx264 -crf 20 -an b_vfr.mp4
# c: HEVC 10-bit bt2020/PQ in MOV
$F "${q[@]}" -t 6 -i $S/mixkit_4332.mp4 -f lavfi -t 6 -i "sine=frequency=500" -vf format=yuv420p10le,setparams=color_primaries=bt2020:color_trc=smpte2084:colorspace=bt2020nc -c:v libx265 -crf 22 -preset fast -tag:v hvc1 -x265-params log-level=error -c:a aac c_hevc10.mov
# d: metadata kitchen sink
printf ';FFMETADATA1\n[CHAPTER]\nTIMEBASE=1/1000\nSTART=0\nEND=3000\ntitle=Secret chapter\n' > ch.txt
printf '1\n00:00:00,000 --> 00:00:03,000\nJohn Doe lives at 12 Main St\n' > s.srt
$F "${q[@]}" -ss 1 -i $S/mixkit_4834.mp4 -frames:v 1 cover.jpg
$F "${q[@]}" -t 8 -i $S/mixkit_4834.mp4 -i cover.jpg -i s.srt -i ch.txt -f lavfi -t 8 -i "sine=frequency=300" -f lavfi -t 8 -i "sine=frequency=700" \
 -map 0:v -map 4:a -map 5:a -map 2:s -map 1:v -c:v libx264 -crf 22 -c:a aac -c:s mov_text -c:v:1 mjpeg -disposition:v:1 attached_pic \
 -map_metadata 3 -timecode 01:02:03:04 \
 -metadata location="+37.7749-122.4194/" -metadata location-eng="+37.7749-122.4194/" -metadata com.apple.quicktime.make=Apple -metadata com.apple.quicktime.model="iPhone 15 Pro" -metadata creation_time=2023-05-17T14:03:22Z -metadata title="Evidence of John Doe" -metadata artist="Officer Smith" -metadata comment="serial ABC123" -metadata:s:v:0 handler_name="SecretHandler" \
 -movflags +use_metadata_tags d_meta.mp4
# e: 4K60
$F "${q[@]}" -t 6 -i $S/crowd_protest_aberfeldy_4k.webm -c:v libx264 -preset veryfast -crf 20 -pix_fmt yuv420p e_4k60.mp4
# f: B-frames, non-zero start (edit list)
$F "${q[@]}" -t 8 -i $S/mixkit_4437.mp4 -f lavfi -t 8 -i "sine=frequency=600" -c:v libx264 -bf 3 -b_strategy 2 -crf 20 -output_ts_offset 2.5 -c:a aac f_bframe_off.mp4
rm -f cover.jpg ch.txt s.srt
