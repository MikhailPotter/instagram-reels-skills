# Local inference beyond Apple Silicon

This proposal covers two independent jobs. Reel Capture produces original-language, time-aligned speech. Reel Breakdown and Profile Review use Gemma to interpret images, audio and text. The suite currently validates the integrated local model path on Apple Silicon. The archive and media tooling also run on Linux.

## First target

Start with Linux x86-64 on CPU. Include WSL2 as a separate verification environment because the archive uses POSIX file locking. Add NVIDIA acceleration on Linux once the same CLI scenarios pass on CPU. Keep the existing Apple defaults for installed projects.

| Job | Candidate | Reason |
|---|---|---|
| Speech on CPU | Multilingual Whisper through whisper.cpp | The standalone Video Review helper already invokes `whisper-cli`, reads timed JSON and handles missing weights. Share that adapter with Capture while preserving the independent installation of both skills. Benchmark a small multilingual model against the current transcripts before selecting a default. [Runtime](https://github.com/ggml-org/whisper.cpp) · [Models](https://github.com/ggml-org/whisper.cpp/blob/master/models/README.md) |
| Speech on NVIDIA | Parakeet Ultra through Photon | The publisher documents this runtime on NVIDIA and supports segment and word timestamps. Compare its output to the existing MLX path on the same recordings before offering it as an accelerator. [Model card](https://huggingface.co/moondream/parakeet-ultra) |
| Reel and profile analysis | The existing pinned Gemma 4 E4B GGUF and projector through llama.cpp | Upstream supports image and audio for E4B and provides CPU and CUDA builds. Start with the current weights. For CPU, disable GPU layers and projector offload. Confirm that both the multimodal executable and the text completion executable work with the selected build. [Multimodal support](https://github.com/ggml-org/llama.cpp/blob/master/docs/multimodal.md) · [Build options](https://github.com/ggml-org/llama.cpp/blob/master/docs/build.md) |

## CPU smoke test

On 28 November 2026 the pinned weights ran through llama.cpp b12816 on an Apple M2 CPU with `--device none -ngl 0` and `--no-mmproj-offload` for the projector. The image executable identified a solid blue frame correctly. The text completion executable answered a short question. The audio executable accepted a one-second 880 Hz sine wave but incorrectly reported speech. This establishes that these binaries run on this CPU. It also gives the audio evaluation a reproducible negative example. Linux x86-64, WSL2 and CUDA still need their own runs.

## Integration and acceptance

1. Let the local setup checker report speech, image, audio and text capabilities independently. Run a small offline inference through each required executable on the target machine. Existence of binaries and correct weight hashes establish only that the installation files are present.
2. For speech, reuse Capture's timeline-aligned mono PCM and its SRT validation. Record the backend, model revision or digest, and settings in the stage cache key. A new backend must produce its own receipt and preserve the previous usable transcript on failure. Keep a local-only choice local if a backend fails.
3. For Gemma, pass the selected device options to the text, image and audio invocations. The profile evaluator uses the same runner. Keep the existing checksum check for weights and projector.
4. Exercise Russian and English speech, silence, music and a delayed audio track. Compare transcript accuracy, timestamps and false speech. For Gemma, test an image cut, a timed audio event and a synthesis that uses both. Record peak memory and elapsed time per clip on a named CPU and GPU. Publish support per tested configuration.
