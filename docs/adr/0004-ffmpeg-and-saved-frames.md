# ffmpeg for encoding, and frames taken from recordings

Protect stores every frame of a timelapse as a full image, so a day at 600x takes about 0.56 GiB. Version 5.1 can re-encode exports, and builds Long-Term Timelapses from Saved Frames.

We run the ffmpeg program instead of using PyAV, which uiprotect already installs. PyAV's packages cannot use VAAPI, the interface for Intel and AMD GPUs on Linux, and a GPU driver crash inside the web server would take every export down with it. A separate process can also be killed cleanly and given a lower priority. The cost is a larger Docker image.

Quality is a target VMAF score, 95 by default, because one fixed setting gives very different results on a still garden and a busy street, and on each GPU. For each export, a binary search encodes a 40-frame sample taken from four points of the day and keeps the smallest result that reaches the target. Debian's ffmpeg is built without VMAF, so the Docker image uses a pinned build from BtbN/FFmpeg-Builds. An ffmpeg without VMAF still works, at a fixed quality.

GPU support is an ordered list of encoders that are simply tried: NVENC, VAAPI, then VAAPI low-power, then the CPU. An encoder that cannot reach the VMAF target counts as not working. Checking for hardware beforehand would need its own rules for each vendor and could still be wrong.

Compression happens after the export is finished and saved. The original is replaced only when the new file has every frame and is smaller, so a failure, cancellation or crash leaves a valid export.

A Saved Frame comes from a 10-second 1x export, not from Protect's snapshot endpoint, because exports are known to have the camera's full resolution. The snapshot endpoint is asked first only because it reports a missing recording clearly.

Keep is a hidden `.<name>.keep` file beside the video, so the export folder remains the only record of what it contains.
