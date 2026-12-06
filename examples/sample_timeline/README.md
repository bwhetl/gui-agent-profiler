# Offline Timeline & Perfetto Export Demo

Generates a standalone interactive HTML swimlane report, a Perfetto-compatible `.trace.json`, a `.requests.json` breakdown, and a SHA-256 `.manifest.json` from the sanitized 3-step sample JSONL logs — without starting any server or VM.

```bash
python tools/import_timeline.py examples/sample_timeline/requests.jsonl examples/sample_timeline/tools.jsonl --output /tmp/sample_timeline.html --no-open --overwrite
```

On Windows PowerShell:

```powershell
python tools/import_timeline.py examples/sample_timeline/requests.jsonl examples/sample_timeline/tools.jsonl --output "$env:TEMP\sample_timeline.html" --no-open --overwrite
```
