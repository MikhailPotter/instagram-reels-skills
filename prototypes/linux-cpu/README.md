# CPU inference for one video

Run this prototype from the repository root with Python 3.11+, FFmpeg, FFprobe, Docker Engine and Docker Compose with `up --wait` and `--wait-timeout`. It runs multilingual Whisper Base on the full video timeline. A single Gemma 4 E4B server then describes one opening frame and up to four seconds of audio independently, and summarizes those observations with the first 2,000 transcript characters. The transcript and sample timestamps use the start of the selected video stream as zero. This is a separate experiment with local files. Use the prototype directly from a clone.

## Prepare once

Pull the CPU images while online. Both commands target Linux x86-64. Docker Desktop on Apple Silicon requires amd64 emulation for this configuration.

```sh
docker pull --platform linux/amd64 ghcr.io/ggml-org/whisper.cpp@sha256:540ccb781ee306dd0e387ac2a5ffb065310976aa046f91671d74fb752b4f40ee
docker pull --platform linux/amd64 ghcr.io/ggml-org/llama.cpp@sha256:472fde764c6c0d48d76f6563aeef68fedb7bb3514b2e2b5b71997cae26412ccb
```

Use an existing directory with the suite's two pinned Gemma files or fetch them alongside the multilingual Whisper Base weights. The three downloads total about 6.3 GB. The runner checks all three SHA-256 digests before starting inference. [Whisper weights](https://huggingface.co/ggerganov/whisper.cpp/tree/5359861c739e955e79d9a303bcbc70fb988958b1) · [Gemma weights and projector](https://huggingface.co/google/gemma-4-E4B-it-qat-q4_0-gguf/tree/4b4a2c1d584be7264f87aac328a1bc739ce81b6c)

```sh
model_dir="${XDG_CACHE_HOME:-$HOME/.cache}/instagram-reels-skills/cpu-models"
mkdir -p "$model_dir"
curl -fL --retry 2 https://huggingface.co/ggerganov/whisper.cpp/resolve/5359861c739e955e79d9a303bcbc70fb988958b1/ggml-base.bin -o "$model_dir/ggml-base.bin"
gemma_url=https://huggingface.co/google/gemma-4-E4B-it-qat-q4_0-gguf/resolve/4b4a2c1d584be7264f87aac328a1bc739ce81b6c
for file in gemma-4-E4B_q4_0-it.gguf gemma-4-E4B-it-mmproj.gguf; do
  curl -fL --retry 2 "$gemma_url/$file" -o "$model_dir/$file.part" && mv "$model_dir/$file.part" "$model_dir/$file" || break
done
```

## Run offline

```sh
python3 prototypes/linux-cpu/run.py /path/to/reel.mp4 \
  --whisper-model "$model_dir/ggml-base.bin" --gemma-dir "$model_dir" \
  --out /path/to/new-result
```

Set `--language en` or `--language ru` to supply the spoken language. The default is automatic detection. Both containers run with networking disabled. The runner sends the JPEG, audio excerpt and text to Gemma over its container-local loopback through `docker compose exec`. Each invocation owns and stops its own containers.

The new directory contains `speech.srt`, Whisper's raw `speech.json`, the exact `frame.jpg` and `opening.wav` sent to Gemma, and `result.json` with answers, timings, sampled interval, image and weight digests. `gemma_cgroup_peak_bytes` includes the Linux file cache when the engine provides cgroup v2 peak accounting. Stage timings include container and client overhead. The start timer ends when Gemma reports ready. The first image request also pays the cost of lazily loaded pages. The prototype caps each image at 140 vision tokens to bound CPU time. Check small on-screen text against the saved full-resolution frame.

## Observed run

On 28 November 2026 both Linux amd64 images ran offline under Docker Desktop emulation on an Apple M2. The Linux VM had 8 virtual CPUs and 7.65 GiB of memory. Both engines used four inference threads. The final run used a clean clone and a local English Reel (`C8ruVuDsaby`, SHA-256 `90212738706f8eb3de943df164acd914a34bafa92323064711687f91a3a5ab81`). The video stream lasted 16.400 s. Language was set to `en`.

| Timed stage | Seconds |
|---|---:|
| Whisper, full video | 14.67 |
| Start Gemma and wait for readiness | 17.02 |
| Gemma, frame at 1.000 s | 118.79 |
| Gemma, original audio from 0 to 4 s | 65.34 |
| Gemma, text synthesis | 98.03 |

Timed stages totaled 313.85 s. The Gemma container reached 7.14 GiB including file cache. Weight verification, media preparation and teardown are outside those timings. A preceding run on the same clip used the runtime's default image budget and took 357.48 s for the frame. Both runs read the teenage-apps caption and its Part 2 label correctly. These are measurements of emulation on this host. Throughput on native Linux x86-64 and accuracy across other clips or languages still require separate measurements.

Whisper produced six segments covering 0.000–16.400 s. Its transcript agrees with the archived transcript about the dorm Wi-Fi feature and local news coverage. One material difference is `the Apple automatically tell you` where the archive has `the app would automatically tell you`. Gemma identified the subject of the opening from audio alone. Its synthesis described the Android app and the use of dorm Wi-Fi to identify friends in their rooms. The frame, audio excerpt and SRT were byte-identical between runs.
